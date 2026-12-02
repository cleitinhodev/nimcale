# SPDX-License-Identifier: GPL-3.0-or-later
"""Cutout mask editor window: brush / eraser / magic wand over the plate image, with a live mask overlay.

The picture is shown as the plate (crop / rotation / mirror applied), the edits are stored in source space
(core/maskedit.py), so they follow the image when the plate is cropped or rotated later.
"""
import math

import moderngl
import numpy as np
from imgui_bundle import imgui, icons_fontawesome_6 as fa
from PIL import Image

from nimcale.core import maskedit
from nimcale.i18n import tr
from nimcale.ui import theme, widgets as W

DISPLAY_MAX = 900                 # longest side of the preview textures
K = imgui.Key


def _stride(h, w):
    return max(1, int(math.ceil(max(h, w) / float(DISPLAY_MAX))))


def base_image(app, o):
    """RGBA display image (row 0 = top of the plate) of the texture (or relief) as the plate sees it."""
    h, w = app.hm.work.shape
    st = _stride(h, w)
    if app.tex is not None:
        rgb = app.mask_source_image("texture")
        rgb = np.nan_to_num(rgb, nan=0.0)
    else:
        g = app.mask_source_image("height")
        rgb = np.repeat(g[..., None], 3, -1)
    pl = o.apply(rgb[::st, ::st])[::-1]
    a = np.ones(pl.shape[:2] + (1,), np.float32)
    arr = (np.clip(np.concatenate([pl, a], -1), 0, 1) * 255 + 0.5).astype(np.uint8)
    return Image.fromarray(np.ascontiguousarray(arr), "RGBA")


def overlay_image(app, o, opacity):
    """RGBA overlay: removed areas tinted red, painted KEEP areas green, the cut edge in magenta."""
    res = app.front_result()
    h, w = app.hm.work.shape
    st = _stride(h, w)
    F = res.sdf if getattr(res, "front_holes", None) is None else np.minimum(res.sdf, res.front_holes)
    # the plate field has the plate grid of the working map: same stride
    inside = (F[::-1] > 0)[::st, ::st]
    layer = app.masker.layer
    ed = None
    if layer is not None:
        ed = o.apply(maskedit.fit_layer(layer, (h, w))[::st, ::st])[::-1]
        if ed.shape != inside.shape:
            hh, ww = min(ed.shape[0], inside.shape[0]), min(ed.shape[1], inside.shape[1])
            ed, inside = ed[:hh, :ww], inside[:hh, :ww]
        if app.masker.stroking:          # live strokes: show the paint before the model is rebuilt
            inside = np.where(ed == maskedit.KEEP, True, np.where(ed == maskedit.REMOVE, False, inside))
    rgba = np.zeros(inside.shape + (4,), np.float32)
    out = ~inside
    rgba[out] = (0.95, 0.12, 0.25, opacity)
    if ed is not None:
        rgba[out & (ed == maskedit.REMOVE)] = (1.0, 0.05, 0.15, min(1.0, opacity + 0.15))
        rgba[inside & (ed == maskedit.KEEP)] = (0.25, 0.95, 0.45, opacity * 0.45)
    edge = inside & ~(np.roll(inside, 1, 0) & np.roll(inside, -1, 0) & np.roll(inside, 1, 1) & np.roll(inside, -1, 1))
    rgba[edge] = (1.0, 0.30, 0.90, 1.0)
    arr = (rgba * 255 + 0.5).astype(np.uint8)
    return Image.fromarray(np.ascontiguousarray(arr), "RGBA")


class MaskEditor:
    def __init__(self, app):
        self.app = app
        self.zoom = 1.0
        self.pan = [0.0, 0.0]
        self.tex = {}
        self.keys = {}
        self.painting = False
        self.panning = False
        self.focused = False
        self.hover_px = None

    # ------------------------------------------------------------------ textures
    def _texture(self, name, key, make):
        if self.keys.get(name) == key and name in self.tex:
            return self.tex[name]
        old = self.tex.pop(name, None)
        if old is not None:
            old.release()
        img = make()
        t = self.app.ctx.texture(img.size, 4, img.tobytes())
        t.filter = (moderngl.LINEAR, moderngl.LINEAR) if name == "base" else (moderngl.NEAREST, moderngl.NEAREST)
        self.tex[name] = t
        self.keys[name] = key
        return t

    # ------------------------------------------------------------------ window
    def window(self):
        app = self.app
        self.focused = False
        if not app.show.get("mask") or app.hm is None or app.result is None or app.ctx is None:
            self.painting = False
            return
        from nimcale.ui.dialogs import center_next
        center_next(980, 720)
        opened, app.show["mask"] = imgui.begin("%s  %s###maskedit" % (fa.ICON_FA_SCISSORS, tr("mk.title")),
                                               app.show["mask"], imgui.WindowFlags_.no_collapse)
        try:
            if opened:
                self.focused = imgui.is_window_focused(imgui.FocusedFlags_.root_and_child_windows)
                self.toolbar()
                self.canvas()
        finally:
            imgui.end()

    def tool_button(self, uid, icon, tip, active):
        return W.icon_button(uid, icon, tip, active=active, size=imgui.ImVec2(34, 30))

    def toolbar(self):
        app, mt = self.app, self.app.masker
        p = app.params
        # ---- tools
        tools = (("brush_keep", fa.ICON_FA_PAINTBRUSH, "brush", "keep", "mk.brush_keep"),
                 ("brush_remove", fa.ICON_FA_ERASER, "brush", "remove", "mk.brush_remove"),
                 ("brush_restore", fa.ICON_FA_ARROW_ROTATE_LEFT, "brush", "restore", "mk.brush_restore"),
                 ("wand", fa.ICON_FA_WAND_MAGIC_SPARKLES, "wand", None, "mk.wand"))
        for i, (uid, icon, tool, act, key) in enumerate(tools):
            if i:
                imgui.same_line(0, 4)
            active = mt.tool == tool and (act is None or mt.action == act)
            if self.tool_button("mk_" + uid, icon, tr(key) + "\n" + tr("mk.tip_" + uid), active):
                mt.tool = tool
                if act:
                    mt.action = act
        imgui.same_line(0, 14)
        # ---- tool options
        if mt.tool == "brush":
            imgui.set_next_item_width(200)
            r_pct = mt.radius * 100.0
            ch, nv = imgui.slider_float("##mk_size", r_pct, 0.2, 25.0, tr("mk.size") + ": %.1f %%",
                                        imgui.SliderFlags_.logarithmic | imgui.SliderFlags_.always_clamp)
            if ch:
                mt.radius = nv / 100.0
            W.tooltip(tr("mk.tip_size"))
        else:
            imgui.set_next_item_width(170)
            ch, nv = imgui.slider_float("##mk_tol", mt.tolerance * 100.0, 0.0, 100.0, tr("mk.tolerance") + ": %.0f",
                                        imgui.SliderFlags_.always_clamp)
            if ch:
                mt.tolerance = nv / 100.0
            W.tooltip(tr("mk.tip_tolerance"))
            imgui.same_line()
            ch, mt.contiguous = imgui.checkbox(tr("mk.contiguous") + "##mk_cont", mt.contiguous)
            W.tooltip(tr("mk.tip_contiguous"))
            imgui.same_line()
            srcs = ("texture", "height")
            imgui.set_next_item_width(150)
            cur = srcs.index(mt.wand_src) if mt.wand_src in srcs else 0
            ch, ni = imgui.combo("##mk_src", cur, [tr("mk.src_" + s) for s in srcs])
            if ch:
                mt.wand_src = srcs[ni]
            W.tooltip(tr("mk.tip_src"))
            imgui.same_line()
            acts = ("remove", "keep", "restore")
            k = W.segmented("mk_wact", [tr("mk.act_" + a) for a in acts],
                            acts.index(mt.action) if mt.action in acts else 0, tip=tr("mk.tip_wand_action"),
                            width=min(330.0, max(180.0, imgui.get_content_region_avail().x)))
            mt.action = acts[k]
        # ---- second row: whole-mask operations
        ops = (("fill_holes", fa.ICON_FA_FILL_DRIP), ("invert", fa.ICON_FA_CIRCLE_HALF_STROKE),
               ("grow", fa.ICON_FA_EXPAND), ("shrink", fa.ICON_FA_COMPRESS), ("smooth", fa.ICON_FA_DROPLET),
               ("despeckle", fa.ICON_FA_BROOM), ("clear", fa.ICON_FA_TRASH_CAN))
        for i, (op, icon) in enumerate(ops):
            if i:
                imgui.same_line(0, 4)
            if self.tool_button("mk_op_" + op, icon, tr("mk." + op) + "\n" + tr("mk.tip_" + op), False):
                try:
                    app.mask_op(op)
                except Exception as e:
                    app.say(str(e), "error")
        imgui.same_line(0, 8)
        imgui.set_next_item_width(110)
        ch, nv = imgui.slider_float("##mk_px", mt.op_px, 1.0, 30.0, "%.0f px", imgui.SliderFlags_.always_clamp)
        if ch:
            mt.op_px = nv
        W.tooltip(tr("mk.tip_op_px"))
        imgui.same_line(0, 14)
        if self.tool_button("mk_undo", fa.ICON_FA_ROTATE_LEFT, tr("act.undo") + " (Ctrl+Z)", False):
            app.pending.append("undo")
        imgui.same_line(0, 4)
        if self.tool_button("mk_redo", fa.ICON_FA_ROTATE_RIGHT, tr("act.redo") + " (Ctrl+Y)", False):
            app.pending.append("redo")
        imgui.same_line(0, 14)
        if self.tool_button("mk_eye", fa.ICON_FA_EYE if mt.overlay else fa.ICON_FA_EYE_SLASH,
                            tr("mk.overlay") + " (O)", mt.overlay):
            mt.overlay = not mt.overlay
        imgui.same_line(0, 4)
        imgui.set_next_item_width(150)
        ch, nv = imgui.slider_float("##mk_op", mt.opacity * 100, 10, 100, tr("mk.opacity") + " %.0f%%",
                                    imgui.SliderFlags_.always_clamp)
        if ch:
            mt.opacity = nv / 100.0
        imgui.same_line(0, 4)
        if self.tool_button("mk_fit", fa.ICON_FA_MAGNIFYING_GLASS, tr("mk.fit") + " (F)", False):
            self.zoom, self.pan = 1.0, [0.0, 0.0]
        # ---- auto holes (same parameter as the Shape tab)
        p.cut_holes = W.checkbox("mk_auto", tr("mk.auto_holes"), p.cut_holes, tip=tr("mk.tip_auto_holes"))
        imgui.same_line(0, 16)
        res = app.front_result()
        n = getattr(res, "n_holes", 0) if res is not None else 0
        col = theme.OK if n else theme.TEXT_DIM
        imgui.text_colored(theme.v4(col), "%s  %s" % (fa.ICON_FA_CIRCLE_NODES, tr("mk.holes_count", n=n)))
        if mt.has_edits():
            imgui.same_line(0, 16)
            imgui.text_colored(theme.v4(theme.PINK), "%s  %s" % (fa.ICON_FA_PEN, tr("mk.edits_on")))

    # ------------------------------------------------------------------ canvas
    def canvas(self):
        app, mt = self.app, self.app.masker
        io = imgui.get_io()
        o = app.mask_orient()
        h, w = app.hm.work.shape
        p = app.params
        bkey = (id(app.hm), id(app.tex), p.fit, p.sx, p.sy, p.ox, p.oy, p.rot, p.level_lo, p.level_hi, p.gamma,
                p.brightness, p.contrast, p.crop_l, p.crop_r, p.crop_t, p.crop_b, p.rot90, p.flip_x, p.flip_y)
        tb = self._texture("base", bkey, lambda: base_image(app, o))
        res = app.front_result()
        okey = (id(res), mt.rev, mt.live if mt.stroking else -1, round(mt.opacity, 2), id(mt.layer))
        to = self._texture("overlay", okey, lambda: overlay_image(app, o, mt.opacity)) if mt.overlay else None
        avail = imgui.get_content_region_avail()
        hint_w = imgui.calc_text_size(tr("mk.hint")).x
        lines = max(1, int(math.ceil(hint_w / max(100.0, avail.x))))
        hint_h = lines * imgui.get_text_line_height_with_spacing() + 6
        cw, ch = max(64.0, avail.x), max(64.0, avail.y - hint_h)
        p0 = imgui.get_cursor_screen_pos()
        imgui.invisible_button("##mk_canvas", imgui.ImVec2(cw, ch),
                               imgui.ButtonFlags_.mouse_button_left | imgui.ButtonFlags_.mouse_button_right |
                               imgui.ButtonFlags_.mouse_button_middle)
        hovered = imgui.is_item_hovered()
        dl = imgui.get_window_draw_list()
        dl.add_rect_filled(p0, imgui.ImVec2(p0.x + cw, p0.y + ch), theme.col32((0.05, 0.03, 0.08), 1.0), 6.0)
        # checkerboard-free fit: image aspect = plate aspect
        iw, ih = tb.size
        fit = min(cw / iw, ch / ih) * 0.96
        s = fit * self.zoom
        dw, dh = iw * s, ih * s
        x0 = p0.x + (cw - dw) * 0.5 + self.pan[0]
        y0 = p0.y + (ch - dh) * 0.5 + self.pan[1]
        dl.push_clip_rect(p0, imgui.ImVec2(p0.x + cw, p0.y + ch), True)
        dl.add_image(imgui.ImTextureRef(tb.glo), imgui.ImVec2(x0, y0), imgui.ImVec2(x0 + dw, y0 + dh))
        if to is not None:
            dl.add_image(imgui.ImTextureRef(to.glo), imgui.ImVec2(x0, y0), imgui.ImVec2(x0 + dw, y0 + dh))
        # mouse -> plate uv -> source pixel
        mx, my = io.mouse_pos.x, io.mouse_pos.y
        u = (mx - x0) / max(1e-6, dw)
        v = 1.0 - (my - y0) / max(1e-6, dh)
        su, sv = o.plate_to_src(u, v)
        px, py = su * w - 0.5, (1.0 - sv) * h - 0.5
        r_src = app.mask_brush_px()
        r_scr = r_src * dw / max(1e-6, o.crop_px[0])
        if hovered or self.painting:
            if mt.tool == "brush":
                col = {"keep": (0.3, 1.0, 0.5), "remove": (1.0, 0.25, 0.35), "restore": (0.8, 0.8, 1.0)}[mt.action]
                if io.key_shift or io.key_alt:
                    col = (0.3, 1.0, 0.5) if io.key_shift else (1.0, 0.25, 0.35)
                dl.add_circle(imgui.ImVec2(mx, my), max(2.0, r_scr), theme.col32(col, 0.95), 48, 2.0)
                dl.add_circle(imgui.ImVec2(mx, my), max(2.0, r_scr) + 1.5, theme.col32((0, 0, 0), 0.5), 48, 1.0)
            else:
                dl.add_line(imgui.ImVec2(mx - 9, my), imgui.ImVec2(mx + 9, my), theme.col32(theme.PINK, 1.0), 2.0)
                dl.add_line(imgui.ImVec2(mx, my - 9), imgui.ImVec2(mx, my + 9), theme.col32(theme.PINK, 1.0), 2.0)
        dl.pop_clip_rect()
        if app.cfg.neon:
            dl.add_rect(p0, imgui.ImVec2(p0.x + cw, p0.y + ch), theme.col32(theme.VIOLET, 0.6), rounding=6.0,
                        thickness=1.5)
        # ---- input
        act = mt.action
        if io.key_shift:
            act = "keep"
        elif io.key_alt:
            act = "remove"
        if hovered and io.mouse_wheel != 0.0:
            if io.key_ctrl:
                mt.radius = float(np.clip(mt.radius * (1.12 ** io.mouse_wheel), 0.002, 0.25))
            else:
                z0 = self.zoom
                self.zoom = float(np.clip(self.zoom * (1.15 ** io.mouse_wheel), 0.5, 24.0))
                k = self.zoom / z0
                cx, cy = p0.x + cw * 0.5 + self.pan[0], p0.y + ch * 0.5 + self.pan[1]
                self.pan[0] += (mx - cx) * (1 - k)
                self.pan[1] += (my - cy) * (1 - k)
        space = imgui.is_key_down(K.space)
        if hovered and (imgui.is_mouse_clicked(1) or imgui.is_mouse_clicked(2) or (space and imgui.is_mouse_clicked(0))):
            self.panning = True
        elif hovered and imgui.is_mouse_clicked(0) and not space:
            inside_img = 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0
            if mt.tool == "wand":
                if inside_img:
                    app.mask_wand(px, py, act)
            else:
                app.commit_now("mask")
                mt.begin((h, w))
                mt.stroke_to(px, py, r_src, act)
                self.painting = True
        if self.panning:
            if not (imgui.is_mouse_down(0) or imgui.is_mouse_down(1) or imgui.is_mouse_down(2)):
                self.panning = False
            else:
                self.pan[0] += io.mouse_delta.x
                self.pan[1] += io.mouse_delta.y
        if self.painting:
            if imgui.is_mouse_down(0):
                if io.mouse_delta.x or io.mouse_delta.y:
                    mt.stroke_to(px, py, r_src, act)
            else:
                mt.end()
                app.after_stroke("mask")
                self.painting = False
        # ---- keys (only while this window has the focus)
        if self.focused and not io.want_text_input and not io.key_ctrl:
            if imgui.is_key_pressed(K.b):
                mt.tool, mt.action = "brush", "keep"
            if imgui.is_key_pressed(K.e):
                mt.tool, mt.action = "brush", "remove"
            if imgui.is_key_pressed(K.w):
                mt.tool = "wand"
            if imgui.is_key_pressed(K.x):
                mt.action = {"keep": "remove", "remove": "keep"}.get(mt.action, mt.action)
            if imgui.is_key_pressed(K.o):
                mt.overlay = not mt.overlay
            if imgui.is_key_pressed(K.f):
                self.zoom, self.pan = 1.0, [0.0, 0.0]
            if imgui.is_key_pressed(K.left_bracket, True):
                mt.radius = max(0.002, mt.radius / 1.15)
            if imgui.is_key_pressed(K.right_bracket, True):
                mt.radius = min(0.25, mt.radius * 1.15)
            if imgui.is_key_pressed(K.escape):
                app.show["mask"] = False
        # ---- hint
        imgui.push_text_wrap_pos(0)
        W.label(tr("mk.hint"))
        imgui.pop_text_wrap_pos()
