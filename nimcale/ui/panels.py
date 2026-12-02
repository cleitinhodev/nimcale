# SPDX-License-Identifier: GPL-3.0-or-later
"""Properties panel (tabs) and inspector."""
import math
import os

import moderngl
import numpy as np
from imgui_bundle import imgui, icons_fontawesome_6 as fa
from PIL import Image

from nimcale.core.params import MATERIALS, MATERIAL_DEFS, BG_PRESETS, SHAPES, ModelParams
from nimcale.core import images
from nimcale.i18n import tr
from nimcale.tools.sculpt import BRUSHES
from nimcale.ui import theme, widgets as W

D = ModelParams()


def ui_texture(app, key, pil_img, size=256):
    t = app.ui_textures.get(key)
    if t is None:
        im = pil_img.copy()
        im.thumbnail((size, size), Image.LANCZOS)
        im = im.convert("RGBA")
        t = app.ctx.texture(im.size, 4, im.tobytes())
        t.filter = (moderngl.LINEAR, moderngl.LINEAR)
        app.ui_textures[key] = t
    return t


OUTLINE_OPTIONS = ("auto:auto", "auto:height", "auto:tex_alpha", "auto:tex_color") + \
    tuple(s for s in SHAPES if s != "auto")


def outline_preview_image(hf, sdf, long_side=256):
    """RGBA PIL image (row 0 = top) of the plate: relief in gray, outside dimmed, outline magenta."""
    h, w = hf.shape
    st = max(1, int(np.ceil(max(h, w) / float(long_side))))
    g = np.clip(hf[::-1][::st, ::st], 0.0, 1.0)
    d = sdf[::-1][::st, ::st] if sdf is not None else np.ones_like(g)
    inside = d > 0
    gmax = float(g[inside].max()) if inside.any() else 1.0
    g = g / max(1e-6, gmax)
    rgb = np.stack([g * 0.85 + 0.1] * 3, -1)
    rgb[~inside] = rgb[~inside] * 0.15 + np.array([0.06, 0.03, 0.10]) * 0.85
    edge = inside & ~(np.roll(inside, 1, 0) & np.roll(inside, -1, 0) & np.roll(inside, 1, 1) & np.roll(inside, -1, 1))
    rgb[edge] = (1.0, 0.25, 0.85)
    a = np.full(g.shape + (1,), 1.0)
    arr = (np.concatenate([rgb, a], -1) * 255 + 0.5).astype(np.uint8)
    return Image.fromarray(np.ascontiguousarray(arr), "RGBA")


def header(text, icon, default_open=True):
    imgui.push_style_color(imgui.Col_.text, theme.v4(theme.LILAC))
    flags = imgui.TreeNodeFlags_.default_open if default_open else 0
    o = imgui.collapsing_header("%s  %s###h_%s" % (icon, text, icon), flags)
    imgui.pop_style_color()
    return o


class Panels:
    def __init__(self, app):
        self.app = app

    # ================================================================== properties
    def properties(self):
        app = self.app
        req = getattr(app, "props_tab_req", None)
        app.props_tab_req = None
        if imgui.begin_tab_bar("##props_tabs", imgui.TabBarFlags_.fitting_policy_shrink | imgui.TabBarFlags_.no_tooltip):
            tabs = (("tab.model", fa.ICON_FA_MOUNTAIN, self.tab_model),
                    ("tab.shape", fa.ICON_FA_COINS, self.tab_shape),
                    ("tab.back", fa.ICON_FA_ROTATE, self.tab_back),
                    ("tab.texture", fa.ICON_FA_IMAGE, self.tab_texture),
                    ("tab.surface", fa.ICON_FA_CUBE, self.tab_surface),
                    ("tab.sculpt", fa.ICON_FA_PAINTBRUSH, self.tab_sculpt),
                    ("tab.scene", fa.ICON_FA_LIGHTBULB, self.tab_scene))
            cur = getattr(self, "cur_tab", "tab.model")
            # the selected tab shows its name when everything fits; otherwise every tab is icon-only
            st = imgui.get_style()
            pad = st.frame_padding.x * 2 + st.item_inner_spacing.x + 2

            def width(t):
                return imgui.calc_text_size(t).x + pad
            need = sum(width(" %s " % ic) for _, ic, _ in tabs) - width(" %s " % fa.ICON_FA_MOUNTAIN) \
                + width("%s  %s" % (fa.ICON_FA_MOUNTAIN, tr(cur)))
            show_name = need <= imgui.get_content_region_avail().x
            for key, icon, fn in tabs:
                flags = imgui.TabItemFlags_.set_selected if req == key.split(".")[1] else 0
                text = "%s  %s" % (icon, tr(key)) if (cur == key and show_name) else " %s " % icon
                sel, _ = imgui.begin_tab_item("%s###%s" % (text, key), None, flags)
                if cur != key or not show_name:
                    W.tooltip(tr(key))
                if sel:
                    self.cur_tab = key
                if sel:
                    imgui.begin_child("##scroll_" + key, imgui.ImVec2(0, 0), 0, imgui.WindowFlags_.none)
                    fn()
                    imgui.dummy(imgui.ImVec2(1, 8))
                    imgui.end_child()
                    imgui.end_tab_item()
            imgui.end_tab_bar()

    # ------------------------------------------------------------------ model
    def tab_model(self):
        app, p = self.app, self.app.params
        mm = p.size_mm
        if header(tr("sec.files"), fa.ICON_FA_FOLDER_OPEN):
            self.file_cards()
        if header(tr("sec.size"), fa.ICON_FA_RULER_COMBINED):
            p.size_mm = W.slider("size_mm", tr("p.size_mm"), p.size_mm, 5.0, 500.0, 40.0, "%.1f mm", log=True,
                                 tip=tr("tip.size_mm"))
        if header(tr("sec.relief"), fa.ICON_FA_MOUNTAIN):
            p.depth = W.slider("depth", tr("p.depth"), p.depth, 0.0, 0.35, D.depth, "%.2f mm", scale=mm,
                               tip=tr("tip.depth"))
            p.thickness = W.slider("thick", tr("p.thickness"), p.thickness, 0.002, 0.35, D.thickness, "%.2f mm",
                                   scale=mm, tip=tr("tip.thickness"))
            p.blur = W.slider("blur", tr("p.blur"), p.blur, 0.0, 20.0, 1.0, "%.1f px", tip=tr("tip.blur"))
            p.detail = W.slider("detail", tr("p.detail"), p.detail, 0.0, 4.0, 0.0, "%.2f", tip=tr("tip.detail"))
            if p.detail > 0:
                p.detail_radius = W.slider("detail_r", tr("p.detail_radius"), p.detail_radius, 1.0, 40.0, 6.0,
                                           "%.1f px")
            p.invert = W.checkbox("invert", tr("p.invert"), p.invert, tip=tr("tip.invert"))
            p.mesh_res = W.slider("res", tr("p.mesh_res"), p.mesh_res, 64, 1500, 600, "%d", integer=True,
                                  tip=tr("tip.mesh_res"))
        if header(tr("sec.levels"), fa.ICON_FA_SLIDERS, default_open=False):
            p.brightness = W.slider("bright", tr("p.brightness"), p.brightness, -0.5, 0.5, 0.0, "%+.2f")
            p.contrast = W.slider("contrast", tr("p.contrast"), p.contrast, 0.2, 4.0, 1.0, "%.2f", log=True)
            p.gamma = W.slider("gamma", tr("p.gamma"), p.gamma, 0.25, 4.0, 1.0, "%.2f", log=True, tip=tr("tip.gamma"))
            p.level_lo = W.slider("lvl_lo", tr("p.level_lo"), p.level_lo, 0.0, 0.95, 0.0, "%.2f", tip=tr("tip.levels"))
            p.level_hi = W.slider("lvl_hi", tr("p.level_hi"), p.level_hi, 0.05, 1.0, 1.0, "%.2f", tip=tr("tip.levels"))
            if p.level_hi <= p.level_lo + 0.02:
                p.level_hi = min(1.0, p.level_lo + 0.02)
            p.threshold = W.slider("thr", tr("p.threshold"), p.threshold, 0.0, 0.95, D.threshold, "%.2f",
                                   tip=tr("tip.threshold"))
        if header(tr("sec.noise"), fa.ICON_FA_WAND_MAGIC_SPARKLES, default_open=False):
            p.noise_amp = W.slider("noise_amp", tr("p.noise_amp"), p.noise_amp, 0.0, 0.2, 0.0, "%.3f",
                                   tip=tr("tip.noise"))
            p.noise_scale = W.slider("noise_scale", tr("p.noise_scale"), p.noise_scale, 2.0, 400.0, 60.0, "%.0f",
                                     log=True)
            p.noise_seed = W.slider("noise_seed", tr("p.noise_seed"), p.noise_seed, 0, 999, 7, "%d", integer=True)

    def file_cards(self):
        app = self.app
        avail = imgui.get_content_region_avail().x
        sz = (avail - 10) / 2.0
        for i, (key, title, obj) in enumerate((("thumb_tex", tr("file.texture"), app.tex),
                                               ("thumb_hm", tr("file.heightmap"), app.hm))):
            if i:
                imgui.same_line()
            imgui.begin_group()
            if obj is not None:
                if key == "thumb_tex":
                    pil = obj.img
                else:
                    pil = Image.fromarray((np.clip(obj.work, 0, 1) * 255).astype(np.uint8), "L")
                t = ui_texture(app, key, pil)
                asp = t.size[1] / float(t.size[0])
                ih = min(sz, sz * asp)
                iw = ih / asp
                if imgui.image_button("##" + key, imgui.ImTextureRef(t.glo), imgui.ImVec2(iw, ih)):
                    app.pending.append("imp_tex" if key == "thumb_tex" else "imp_hm")
                W.tooltip(tr("file.click_to_replace"))
                imgui.text_colored(theme.v4(theme.LILAC), title)
                name = os.path.basename(obj.path or "-")
                if len(name) > 22:
                    name = name[:10] + "…" + name[-10:]
                W.label(name)
                W.label("%d x %d px" % tuple(obj.orig_size))
            imgui.end_group()
        if W.wide_button("%s  %s" % (fa.ICON_FA_FILE_IMPORT, tr("act.import_both")), "imp_both"):
            app.pending.append("imp_both")
        W.label(tr("file.drop_hint"))

    # ------------------------------------------------------------------ shape
    def tab_shape(self):
        app, p = self.app, self.app.params
        mm = p.size_mm
        theme.section_title(tr("sec.presets"), fa.ICON_FA_STAR)
        cols = [("preset.coin", fa.ICON_FA_COINS), ("preset.medal", fa.ICON_FA_MEDAL),
                ("preset.plate", fa.ICON_FA_SQUARE), ("preset.outline", fa.ICON_FA_DRAW_POLYGON),
                ("preset.tile", fa.ICON_FA_TABLE_CELLS_LARGE)]
        avail = imgui.get_content_region_avail().x
        bw = (avail - 4 * 4) / 5.0
        for i, (k, ic) in enumerate(cols):
            if i:
                imgui.same_line(0, 4)
            if imgui.button("%s##%s" % (ic, k), imgui.ImVec2(bw, 34)):
                app.pending.append(k)
            W.tooltip(tr(k) + "\n" + tr(k + ".tip"))
        imgui.dummy(imgui.ImVec2(1, 2))
        if header(tr("sec.outline"), fa.ICON_FA_DRAW_POLYGON):
            mode = W.segmented("cut", [tr("shape.plate"), tr("shape.cutout")], 1 if p.cutout else 0,
                               tip=tr("tip.cutout"))
            p.cutout = bool(mode)
            if p.cutout:
                self.outline_controls()
            p.smooth_edge = W.checkbox("smooth", tr("p.smooth_edge"), p.smooth_edge, tip=tr("tip.smooth_edge"))
        if header(tr("mk.section"), fa.ICON_FA_SCISSORS):
            self.mask_controls()
        if header(tr("sec.edge"), fa.ICON_FA_RING):
            before = (p.rim_width, p.rim_height, p.bevel)
            p.rim_width = W.slider("rim_w", tr("p.rim_width"), p.rim_width, 0.0, 0.15, 0.0, "%.2f mm", scale=mm,
                                   tip=tr("tip.rim"))
            p.rim_height = W.slider("rim_h", tr("p.rim_height"), p.rim_height, -1.0, 1.5, 0.0, "%.0f %%", scale=100.0,
                                    tip=tr("tip.rim_h"))
            p.bevel = W.slider("bevel", tr("p.bevel"), p.bevel, 0.0, 0.15, 0.0, "%.2f mm", scale=mm,
                               tip=tr("tip.bevel"))
            if (p.rim_width, p.rim_height, p.bevel) != before:
                app.mark_shape_choice()       # chosen by the user: kept when a new image is imported

    # ------------------------------------------------------------------ outline (Shape / Recorte)
    def outline_controls(self):
        app, p = self.app, self.app.params
        mm = p.size_mm
        opts = OUTLINE_OPTIONS
        cur = ("auto:" + p.outline_src) if p.shape == "auto" else p.shape
        idx = opts.index(cur) if cur in opts else 0
        W.label(tr("p.outline_src"))
        imgui.set_next_item_width(-1)
        ch, nidx = imgui.combo("##outline_src", idx, [tr("outline." + o[5:]) if o.startswith("auto:") else tr("shape." + o) for o in opts])
        W.tooltip(tr("tip.outline_src"))
        if ch and nidx != idx:
            o = opts[nidx]
            if o.startswith("auto:"):
                p.shape, p.outline_src = "auto", o[5:]
            else:
                p.shape = o
                app.mark_shape_choice()
                app.refit_shape()
        if p.shape != "auto":
            if W.wide_button("%s  %s" % (fa.ICON_FA_CROSSHAIRS, tr("act.fit_shape")), "fit_shape",
                             tip=tr("tip.fit_shape")):
                app.refit_shape()
            if p.shape in ("circle", "hexagon", "octagon"):
                r = W.slider("rx", tr("p.radius"), p.shape_rx, 0.02, 0.8, 0.47, "%.2f mm", scale=mm)
                p.shape_rx = p.shape_ry = r
            else:
                p.shape_rx = W.slider("rx", tr("p.half_w"), p.shape_rx, 0.02, 0.8, 0.47, "%.2f mm", scale=mm)
                p.shape_ry = W.slider("ry", tr("p.half_h"), p.shape_ry, 0.02, 0.8, 0.47, "%.2f mm", scale=mm)
            if p.shape == "rounded":
                p.shape_round = W.slider("round", tr("p.corner"), p.shape_round, 0.0, 1.0, 0.25, "%.2f")
            p.shape_cx = W.slider("cx", tr("p.center_x"), p.shape_cx, -0.5, 0.5, 0.0, "%+.2f mm", scale=mm)
            p.shape_cy = W.slider("cy", tr("p.center_y"), p.shape_cy, -0.5, 0.5, 0.0, "%+.2f mm", scale=mm)
            if p.shape != "circle":
                p.shape_rot = W.slider("srot", tr("p.shape_rot"), p.shape_rot, -180.0, 180.0, 0.0, "%+.1f°")
            return
        # ---- automatic outline fine tuning
        src = p.outline_src
        if src in ("auto", "height", "tex_color"):
            bg_opts = ("auto", "dark", "white", "transparent", "color") if src != "tex_color" else ("auto", "color")
            bidx = bg_opts.index(p.bg_mode) if p.bg_mode in bg_opts else 0
            W.label(tr("p.bg_mode"))
            imgui.set_next_item_width(-1)
            ch, nb = imgui.combo("##bg_mode", bidx, [tr("bg." + b) for b in bg_opts])
            W.tooltip(tr("tip.bg_mode"))
            if ch:
                p.bg_mode = bg_opts[nb]
            if p.bg_mode == "color":
                ch, col = imgui.color_edit3("%s##bgcol" % tr("p.bg_color"), [p.bg_r, p.bg_g, p.bg_b],
                                            imgui.ColorEditFlags_.no_inputs)
                if ch:
                    p.bg_r, p.bg_g, p.bg_b = (float(c) for c in col)
                imgui.same_line()
                if imgui.small_button("%s##pickbg" % tr("act.pick_border")):
                    self.pick_border_color()
                W.tooltip(tr("tip.pick_border"))
        if src != "tex_alpha":
            thr_label = tr("p.tolerance") if (p.bg_mode == "color" or src == "tex_color") else tr("p.threshold")
            p.threshold = W.slider("thr2", thr_label, p.threshold, 0.0, 0.95, D.threshold, "%.2f",
                                   tip=tr("tip.threshold"))
        info = app.result.info if app.result is not None else {}
        if info.get("source"):
            imgui.push_text_wrap_pos(0.0)
            W.label(tr("cut.detected", src=tr("outline." + info["source"]),
                       bg=tr("bg." + info.get("bg", "auto")) if info.get("bg") != "border" else tr("bg.border"),
                       pct=100.0 * info.get("coverage", 0.0)))
            imgui.pop_text_wrap_pos()
        app.view.show_outline = W.checkbox("mprev", tr("p.outline_preview"), app.view.show_outline,
                                           tip=tr("tip.outline_preview"))
        if app.view.show_outline:
            self.outline_preview()
        p.mask_grow = W.slider("mgrow", tr("p.mask_grow"), p.mask_grow, -40.0, 40.0, 0.0, "%+.1f px",
                               tip=tr("tip.mask_grow"))
        p.mask_smooth = W.slider("msmooth", tr("p.mask_smooth"), p.mask_smooth, 0.0, 20.0, 0.0, "%.1f px",
                                 tip=tr("tip.mask_smooth"))
        p.mask_feather = W.slider("mfeather", tr("p.mask_feather"), p.mask_feather, 0.0, 10.0, 0.0, "%.1f px",
                                  tip=tr("tip.mask_feather"))
        p.fill_holes = W.checkbox("mholes", tr("p.fill_holes"), p.fill_holes, tip=tr("tip.fill_holes"))
        p.keep_largest = W.checkbox("mlargest", tr("p.keep_largest"), p.keep_largest, tip=tr("tip.keep_largest"))
        if not p.keep_largest:
            p.min_island = W.slider("misland", tr("p.min_island"), p.min_island, 0.0, 5.0, D.min_island, "%.2f %%",
                                    log=False, tip=tr("tip.min_island"))

    def mask_controls(self):
        """Precise cutout: interior holes + the mask editor (brush / eraser / magic wand)."""
        app, p = self.app, self.app.params
        mt = app.masker
        imgui.push_text_wrap_pos(0)
        W.label(tr("mk.intro"))
        imgui.push_style_color(imgui.Col_.button, theme.v4((0.62, 0.22, 0.72), 1.0))
        if W.wide_button("%s  %s" % (fa.ICON_FA_SCISSORS, tr("mk.close") if app.show["mask"] else tr("mk.open")),
                         "mk_open", tip=tr("mk.tip_open"), height=30):
            app.pending.append("mask_editor")
        imgui.pop_style_color()
        p.cut_holes = W.checkbox("mk_auto_p", tr("mk.auto_holes"), p.cut_holes, tip=tr("mk.tip_auto_holes"))
        if p.cut_holes:
            p.hole_min = W.slider("mk_hmin", tr("mk.hole_min"), p.hole_min, 0.0, 5.0, D.hole_min, "%.2f %%",
                                  tip=tr("mk.tip_hole_min"))
        res = app.front_result()
        n = getattr(res, "n_holes", 0) if res is not None else 0
        imgui.text_colored(theme.v4(theme.OK if n else theme.TEXT_DIM),
                           "%s  %s" % (fa.ICON_FA_CIRCLE_NODES, tr("mk.holes_count", n=n)))
        if mt.has_edits():
            imgui.text_colored(theme.v4(theme.PINK), "%s  %s" % (fa.ICON_FA_PEN, tr("mk.edits_on")))
        avail = imgui.get_content_region_avail().x
        ops = (("fill_holes", fa.ICON_FA_FILL_DRIP), ("invert", fa.ICON_FA_CIRCLE_HALF_STROKE),
               ("despeckle", fa.ICON_FA_BROOM), ("clear", fa.ICON_FA_TRASH_CAN))
        bw = (avail - 4 * (len(ops) - 1)) / float(len(ops))
        for i, (op, icon) in enumerate(ops):
            if i:
                imgui.same_line(0, 4)
            if imgui.button("%s##mkp_%s" % (icon, op), imgui.ImVec2(bw, 28)):
                app.pending.append("mask_op:" + op)
            W.tooltip(tr("mk." + op) + "\n" + tr("mk.tip_" + op))
        imgui.pop_text_wrap_pos()

    def pick_border_color(self):
        app, p = self.app, self.app.params
        from nimcale.core.images import border_color
        if p.outline_src == "tex_color" and app.tex is not None:
            p.bg_r, p.bg_g, p.bg_b = border_color(app.tex.img)
        elif app.hm is not None:
            from nimcale.core.cutout import border_values
            v = float(np.median(border_values(app.hm.work)))
            p.bg_r = p.bg_g = p.bg_b = v

    def outline_preview(self):
        """2D live preview: plate height map, outside dimmed, outline in magenta."""
        app = self.app
        res = app.result
        if res is None:
            return
        key = (id(res.hf), id(res.sdf), id(res.holes))
        t = app.ui_textures.get("cut_prev")
        if t is None or getattr(self, "_prev_key", None) != key:
            if t is not None:
                t.release()
            img = outline_preview_image(res.hf, res.cut_field() if hasattr(res, "cut_field") else res.sdf)
            t = app.ctx.texture(img.size, 4, img.tobytes())
            t.filter = (moderngl.LINEAR, moderngl.LINEAR)
            app.ui_textures["cut_prev"] = t
            self._prev_key = key
        avail = imgui.get_content_region_avail().x
        asp = t.size[1] / float(t.size[0])
        iw = min(avail, 260.0)
        imgui.image(imgui.ImTextureRef(t.glo), imgui.ImVec2(iw, iw * asp))
        W.tooltip(tr("tip.outline_preview"))

    # ------------------------------------------------------------------ surface (imported 3D model)
    SAMPLE_ICONS = dict(cup=fa.ICON_FA_MUG_SAUCER, mug=fa.ICON_FA_MUG_HOT, bottle=fa.ICON_FA_WINE_BOTTLE,
                        vase=fa.ICON_FA_JAR, ball=fa.ICON_FA_FUTBOL, box=fa.ICON_FA_CUBE, can=fa.ICON_FA_DATABASE,
                        plate=fa.ICON_FA_CIRCLE, tag=fa.ICON_FA_TAG, slab=fa.ICON_FA_MOBILE_SCREEN,
                        pen_holder=fa.ICON_FA_PEN, lamp_shade=fa.ICON_FA_LIGHTBULB)

    def sample_grid(self):
        from nimcale.core.surface import SAMPLES
        app = self.app
        avail = imgui.get_content_region_avail().x
        cols = 3 if avail > 420 else 2
        bw = (avail - 4 * (cols - 1)) / cols
        for i, s in enumerate(SAMPLES):
            if i % cols:
                imgui.same_line(0, 4)
            sel = app.surface is not None and getattr(app.surface, "sample", None) == s
            if sel:
                imgui.push_style_color(imgui.Col_.button, theme.v4((0.62, 0.22, 0.72), 1.0))
            label = "%s  %s##smp_%s" % (self.SAMPLE_ICONS.get(s, fa.ICON_FA_CUBE), tr("sample." + s), s)
            if imgui.button(label, imgui.ImVec2(bw, 28)):
                app.pending.append("sample:" + s)
            if sel:
                imgui.pop_style_color()
            W.tooltip(tr("tip.sample"))

    def tab_surface(self):
        from nimcale.core.surface import PROJECTIONS, AXES
        app, p = self.app, self.app.params
        m = app.surface
        imgui.push_text_wrap_pos(0)
        if m is None:
            theme.section_title(tr("srf.title"), fa.ICON_FA_CUBE)
            W.label(tr("srf.intro"))
            imgui.dummy(imgui.ImVec2(1, 4))
            imgui.push_style_color(imgui.Col_.button, theme.v4((0.62, 0.22, 0.72), 1.0))
            if W.wide_button("%s  %s" % (fa.ICON_FA_FILE_IMPORT, tr("act.imp_surface")), "imp_srf", height=32):
                app.pending.append("imp_surface")
            imgui.pop_style_color()
            W.label(tr("srf.formats"))
            theme.section_title(tr("srf.samples"), fa.ICON_FA_SHAPES)
            self.sample_grid()
            imgui.pop_text_wrap_pos()
            return
        sr = app.surface_result
        # ---- model card
        theme.section_title(tr("srf.title"), fa.ICON_FA_CUBE)
        name = tr("sample." + m.sample) if getattr(m, "sample", None) else m.name
        imgui.text_colored(theme.v4(theme.LILAC), name)
        W.label(tr("srf.info", tris="{:,}".format(m.n_faces).replace(",", "."), parts=m.parts))
        if m.watertight:
            imgui.text_colored(theme.v4(theme.OK), "%s  %s" % (fa.ICON_FA_CIRCLE_CHECK, tr("srf.closed")))
        else:
            imgui.text_colored(theme.v4(theme.WARN), "%s  %s" % (fa.ICON_FA_TRIANGLE_EXCLAMATION, tr("srf.open")))
        avail = imgui.get_content_region_avail().x
        bw = (avail - 6) / 2
        if imgui.button("%s  %s##srf_change" % (fa.ICON_FA_FOLDER_OPEN, tr("act.change_surface")), imgui.ImVec2(bw, 28)):
            app.pending.append("imp_surface")
        imgui.same_line(0, 6)
        if imgui.button("%s  %s##srf_samples" % (fa.ICON_FA_SHAPES, tr("srf.samples")), imgui.ImVec2(bw, 28)):
            imgui.open_popup("##samples_pop")
        if imgui.begin_popup("##samples_pop"):
            self.sample_grid()
            imgui.end_popup()
        imgui.push_style_color(imgui.Col_.button, theme.v4((0.55, 0.12, 0.30), 1.0))
        imgui.push_style_color(imgui.Col_.button_hovered, theme.v4((0.75, 0.18, 0.40), 1.0))
        if W.wide_button("%s  %s" % (fa.ICON_FA_CIRCLE_XMARK, tr("act.remove_surface")), "rm_srf", height=30,
                         tip=tr("tip.remove_surface")):
            app.pending.append("remove_surface")
        imgui.pop_style_color(2)
        # ---- projection
        if header(tr("srf.sec_projection"), fa.ICON_FA_LAYER_GROUP):
            W.label(tr("srf.projection"))
            imgui.set_next_item_width(-1)
            idx = PROJECTIONS.index(p.srf_proj) if p.srf_proj in PROJECTIONS else 0
            ch, ni = imgui.combo("##srf_proj", idx, [tr("proj." + x) for x in PROJECTIONS])
            W.tooltip(tr("tip.projection"))
            if ch and ni != idx:
                p.srf_proj = PROJECTIONS[ni]
                if p.srf_proj in ("planar", "decal") and p.srf_axis in ("top", "bottom"):
                    p.srf_axis = "front"
                elif p.srf_proj in ("cylinder", "sphere") and p.srf_axis not in ("top", "bottom", "left", "front"):
                    p.srf_axis = "top"
            if sr is not None and p.srf_proj == "auto":
                W.label(tr("srf.detected", mode=tr("proj." + sr.mode),
                           axis=tr("axis." + sr.axis) if sr.mode not in ("uv", "box") else "-"))
            if p.srf_proj in ("cylinder", "sphere", "planar", "decal"):
                key = "srf.axis_cyl" if p.srf_proj in ("cylinder", "sphere") else "srf.axis_dir"
                W.label(tr(key))
                imgui.set_next_item_width(-1)
                ai = AXES.index(p.srf_axis) if p.srf_axis in AXES else 0
                ch, na = imgui.combo("##srf_axis", ai, [tr("axis." + x) for x in AXES])
                if ch:
                    p.srf_axis = AXES[na]
            if p.srf_proj == "uv" and not m.has_uv:
                imgui.text_colored(theme.v4(theme.WARN), tr("srf.no_uv"))
            eff = sr.mode if sr is not None else p.srf_proj
            if eff in ("cylinder", "planar", "decal"):
                W.label(tr("srf.fit"))
                imgui.set_next_item_width(-1)
                fits = ("stretch", "width", "height")
                fi = fits.index(p.srf_fit) if p.srf_fit in fits else 0
                ch, nf = imgui.combo("##srf_fit", fi, [tr("fit." + x) for x in fits])
                W.tooltip(tr("tip.srf_fit"))
                if ch:
                    p.srf_fit = fits[nf]
            if eff == "cylinder":
                p.srf_outer = W.checkbox("srf_outer", tr("srf.outer"), p.srf_outer, tip=tr("tip.srf_outer"))
                p.srf_caps = W.checkbox("srf_caps", tr("srf.caps"), p.srf_caps)
            p.srf_tile = W.checkbox("srf_tile", tr("srf.tile"), p.srf_tile, tip=tr("tip.srf_tile"))
            p.srf_mirror = W.checkbox("srf_mirror", tr("srf.mirror"), p.srf_mirror)
            p.srf_use_cut = W.checkbox("srf_cut", tr("srf.use_cut"), p.srf_use_cut, tip=tr("tip.srf_use_cut"))
        # ---- placement of the image
        if header(tr("srf.sec_place"), fa.ICON_FA_ARROWS_UP_DOWN_LEFT_RIGHT):
            p.srf_ou = W.slider("srf_ou", tr("srf.offset_u"), p.srf_ou, -1.0, 1.0, 0.0, "%+.3f", tip=tr("tip.srf_offset"))
            p.srf_ov = W.slider("srf_ov", tr("srf.offset_v"), p.srf_ov, -1.0, 1.0, 0.0, "%+.3f", tip=tr("tip.srf_offset"))
            p.srf_scale = W.slider("srf_scale", tr("srf.scale"), p.srf_scale, 0.05, 4.0, 1.0, "%.3f", log=True,
                                   tip=tr("tip.srf_scale"))
            p.srf_lock = W.checkbox("srf_lock", tr("srf.lock"), p.srf_lock)
            p.srf_sx = W.slider("srf_sx", tr("srf.prop_x"), p.srf_sx, 0.2, 5.0, 1.0, "%.3f", log=True)
            if not p.srf_lock:
                p.srf_sy = W.slider("srf_sy", tr("srf.prop_y"), p.srf_sy, 0.2, 5.0, 1.0, "%.3f", log=True)
            p.srf_rot = W.slider("srf_rot", tr("srf.rotation"), p.srf_rot, -180.0, 180.0, 0.0, "%+.1f°")
            if (sr.mode if sr is not None else p.srf_proj) in ("cylinder", "sphere"):
                p.srf_seam = W.slider("srf_seam", tr("srf.seam"), p.srf_seam, -180.0, 180.0, 0.0, "%+.0f°",
                                      tip=tr("tip.srf_seam"))
            if W.wide_button("%s  %s" % (fa.ICON_FA_ARROWS_ROTATE, tr("srf.reset_place")), "srf_reset_place"):
                d = ModelParams()
                for k in ("srf_ou", "srf_ov", "srf_scale", "srf_sx", "srf_sy", "srf_lock", "srf_rot", "srf_seam",
                          "srf_mirror", "srf_fit"):
                    setattr(p, k, getattr(d, k))
        # ---- relief on the surface
        if header(tr("srf.sec_relief"), fa.ICON_FA_MOUNTAIN):
            mm = p.size_mm
            dmm = W.slider("srf_depth", tr("srf.relief_mm"), p.depth * mm, 0.0, 10.0, D.depth * 40.0, "%.2f mm",
                           tip=tr("tip.srf_relief"))
            if dmm != p.depth * mm:
                p.depth = dmm / mm
            p.invert = W.checkbox("srf_inv", tr("p.invert"), p.invert)
            p.blur = W.slider("srf_blur", tr("p.blur"), p.blur, 0.0, 12.0, D.blur, "%.1f px")
            p.srf_detail = W.slider("srf_detail", tr("srf.detail"), p.srf_detail, 60, 900, D.srf_detail, "%d",
                                    integer=True, tip=tr("tip.srf_detail"))
            if sr is not None:
                W.label(tr("srf.density", tris="{:,}".format(sr.n_tris).replace(",", "."), hd=app.cfg.hd_nodes))
        # ---- the model itself
        if header(tr("srf.sec_model"), fa.ICON_FA_CUBE, default_open=False):
            ups = ("auto", "z", "y", "x")
            W.label(tr("srf.up"))
            imgui.set_next_item_width(-1)
            ui = ups.index(p.srf_up) if p.srf_up in ups else 0
            ch, nu = imgui.combo("##srf_up", ui, [tr("srf.up_" + u) for u in ups])
            if ch:
                p.srf_up = ups[nu]
            p.srf_size = W.slider("srf_size", tr("srf.size"), p.srf_size, 5.0, 500.0, m.default_size(), "%.1f mm",
                                  log=True, tip=tr("tip.srf_size"))
            for ax in ("x", "y", "z"):
                k = "srf_r" + ax
                setattr(p, k, W.slider(k, tr("srf.rot_" + ax), getattr(p, k), -180.0, 180.0, 0.0, "%+.0f°"))
            ch, col = imgui.color_edit3("%s##srf_col" % tr("srf.color"), [p.srf_r, p.srf_g, p.srf_b],
                                        imgui.ColorEditFlags_.no_inputs)
            if ch:
                p.srf_r, p.srf_g, p.srf_b = (float(c) for c in col)
            W.tooltip(tr("tip.srf_color"))
        imgui.pop_text_wrap_pos()

    # ------------------------------------------------------------------ texture
    def tab_texture(self):
        app, p, v = self.app, self.app.params, self.app.view
        if header(tr("sec.view_mode"), fa.ICON_FA_EYE):
            v.mode = W.segmented("mode", [tr("mode.texture"), tr("mode.height"), tr("mode.mix")], v.mode)
            if v.mode == 2:
                v.mix = W.slider("mix", tr("p.mix"), v.mix, 0.0, 1.0, 0.5, "%.2f", tip=tr("tip.mix"))
        if header(tr("sec.align"), fa.ICON_FA_UP_DOWN_LEFT_RIGHT):
            W.label(tr("p.fit"))
            p.fit = W.segmented("fit", [tr("fit.stretch"), tr("fit.fill"), tr("fit.contain")], p.fit)
            su = math.sqrt(p.sx * p.sy)
            ra = p.sx / p.sy
            nsu = W.slider("su", tr("p.tex_scale"), su, 0.1, 5.0, 1.0, "%.3f", log=True)
            nra = W.slider("ra", tr("p.tex_ratio"), ra, 0.4, 2.5, 1.0, "%.3f", log=True)
            if nsu != su or nra != ra:
                p.sx = nsu * math.sqrt(nra)
                p.sy = nsu / math.sqrt(nra)
            p.ox = W.slider("ox", tr("p.tex_x"), p.ox, -1.0, 1.0, 0.0, "%+.4f")
            p.oy = W.slider("oy", tr("p.tex_y"), p.oy, -1.0, 1.0, 0.0, "%+.4f")
            p.rot = W.slider("trot", tr("p.tex_rot"), p.rot, -180.0, 180.0, 0.0, "%+.2f°")
            avail = imgui.get_content_region_avail().x
            bw = (avail - 8) / 2
            if imgui.button("%s %s##al0" % (fa.ICON_FA_ARROWS_ROTATE, tr("act.zero")), imgui.ImVec2(bw, 0)):
                p.reset_align()
            imgui.same_line()
            if imgui.button("%s %s##al1" % (fa.ICON_FA_WAND_MAGIC_SPARKLES, tr("act.auto_align")), imgui.ImVec2(bw, 0)):
                app.pending.append("auto_align")
            W.tooltip(tr("tip.auto_align"))
            if imgui.button("%s %s##al2" % (fa.ICON_FA_FLOPPY_DISK, tr("act.save_align")), imgui.ImVec2(bw, 0)):
                app.pending.append("save_align")
            imgui.same_line()
            if imgui.button("%s %s##al3" % (fa.ICON_FA_FOLDER_OPEN, tr("act.load_align")), imgui.ImVec2(bw, 0)):
                app.pending.append("load_align")
            W.label(tr("tip.align_keys"))
        if header(tr("sec.transform"), fa.ICON_FA_CROP_SIMPLE, default_open=False):
            avail = imgui.get_content_region_avail().x
            bw = (avail - 3 * 6) / 4
            for i, (act, ic, k) in enumerate((("flip_x", fa.ICON_FA_LEFT_RIGHT, "act.flip_x"),
                                              ("flip_y", fa.ICON_FA_UP_DOWN, "act.flip_y"),
                                              ("rot_l", fa.ICON_FA_ROTATE_LEFT, "act.rot_l"),
                                              ("rot_r", fa.ICON_FA_ROTATE_RIGHT, "act.rot_r"))):
                if i:
                    imgui.same_line(0, 6)
                if imgui.button("%s##%s" % (ic, act), imgui.ImVec2(bw, 30)):
                    app.pending.append(act)
                W.tooltip(tr(k))
            W.label(tr("p.crop"))
            p.crop_l = W.slider("cl", tr("p.crop_l"), p.crop_l, 0.0, 0.45, 0.0, "%.0f %%", scale=100.0)
            p.crop_r = W.slider("cr", tr("p.crop_r"), p.crop_r, 0.0, 0.45, 0.0, "%.0f %%", scale=100.0)
            p.crop_t = W.slider("ct", tr("p.crop_t"), p.crop_t, 0.0, 0.45, 0.0, "%.0f %%", scale=100.0)
            p.crop_b = W.slider("cb", tr("p.crop_b"), p.crop_b, 0.0, 0.45, 0.0, "%.0f %%", scale=100.0)

    # ------------------------------------------------------------------ sculpt
    def tab_sculpt(self):
        app = self.app
        sc = app.sculptor
        on = app.tool == "sculpt"
        if on:
            imgui.push_style_color(imgui.Col_.button, theme.v4((0.70, 0.25, 0.75), 1.0))
        if W.wide_button("%s  %s" % (fa.ICON_FA_PAINTBRUSH, tr("sculpt.on") if on else tr("sculpt.off")),
                         "sculpt_toggle", height=34):
            app.tool = "orbit" if on else "sculpt"
        if on:
            imgui.pop_style_color()
        theme.section_title(tr("sculpt.brush"), fa.ICON_FA_BRUSH)
        icons = {"raise": fa.ICON_FA_ARROW_UP, "lower": fa.ICON_FA_ARROW_DOWN, "smooth": fa.ICON_FA_WATER,
                 "flatten": fa.ICON_FA_GRIP_LINES, "erase": fa.ICON_FA_ERASER}
        avail = imgui.get_content_region_avail().x
        bw = (avail - 4 * 4) / 5.0
        for i, b in enumerate(BRUSHES):
            if i:
                imgui.same_line(0, 4)
            sel = sc.brush == b
            if sel:
                imgui.push_style_color(imgui.Col_.button, theme.v4((0.70, 0.25, 0.75), 1.0))
            if imgui.button("%s##br_%s" % (icons[b], b), imgui.ImVec2(bw, 34)):
                sc.brush = b
                app.tool = "sculpt"
            if sel:
                imgui.pop_style_color()
            W.tooltip(tr("brush." + b) + "\n" + tr("brush.%s.tip" % b))
        imgui.text_colored(theme.v4(theme.LILAC), tr("brush." + sc.brush))
        mm = app.params.size_mm
        sc.radius = W.slider("br_r", tr("sculpt.radius"), sc.radius, 0.003, 0.5, 0.05, "%.2f mm", scale=mm, log=True,
                             tip=tr("tip.brush_radius"))
        sc.strength = W.slider("br_s", tr("sculpt.strength"), sc.strength, 0.02, 2.0, 0.5, "%.2f", log=True)
        imgui.dummy(imgui.ImVec2(1, 4))
        if W.wide_button("%s  %s" % (fa.ICON_FA_TRASH_CAN, tr("sculpt.clear")), "sculpt_clear"):
            app.pending.append("sculpt_clear")
        imgui.dummy(imgui.ImVec2(1, 4))
        imgui.push_text_wrap_pos(0)
        W.label(tr("sculpt.help"))
        imgui.pop_text_wrap_pos()

    # ------------------------------------------------------------------ back side ("Verso")
    BACK_MODE_ICONS = {"flat": fa.ICON_FA_SQUARE, "mirror": fa.ICON_FA_COINS, "coin2": fa.ICON_FA_CIRCLE_HALF_STROKE,
                       "hollow": fa.ICON_FA_BOX_OPEN, "ribs": fa.ICON_FA_TABLE_CELLS}
    BACK_PRESET_ICONS = {"coin": fa.ICON_FA_COINS, "keychain": fa.ICON_FA_KEY, "magnet": fa.ICON_FA_MAGNET,
                         "wall": fa.ICON_FA_IMAGE_PORTRAIT, "stand": fa.ICON_FA_RULER_VERTICAL,
                         "light": fa.ICON_FA_FEATHER}

    def pos_sliders(self, uid, p, kx, ky):
        mm = p.size_mm
        hx = getattr(p, kx)
        hy = getattr(p, ky)
        setattr(p, kx, W.slider(uid + "_x", tr("bk.pos_x"), hx, -0.55, 0.55, getattr(D, kx), "%.1f mm", scale=mm,
                                tip=tr("tip.bk_pos")))
        setattr(p, ky, W.slider(uid + "_y", tr("bk.pos_y"), hy, -0.55, 0.55, getattr(D, ky), "%.1f mm", scale=mm,
                                tip=tr("tip.bk_pos")))

    def tab_back(self):
        from nimcale.core.back import BACK_MODES, RIB_PATTERNS
        from nimcale.ui.shell import BACK_PRESETS
        app, p = self.app, self.app.params
        mm = p.size_mm
        imgui.push_text_wrap_pos(0)
        if app.surface is not None:
            imgui.text_colored(theme.v4(theme.WARN), "%s  %s" % (fa.ICON_FA_CIRCLE_INFO, tr("bk.surface_note")))
            imgui.dummy(imgui.ImVec2(1, 4))
        theme.section_title(tr("bk.title"), fa.ICON_FA_ROTATE)
        W.label(tr("bk.intro"))
        imgui.push_style_color(imgui.Col_.button, theme.v4((0.62, 0.22, 0.72), 1.0))
        back_now = app.showing_back()
        if W.wide_button("%s  %s" % (fa.ICON_FA_ROTATE, tr("bk.show_front") if back_now else tr("bk.flip")),
                         "bk_flip", tip=tr("tip.bk_flip"), height=30):
            app.pending.append("flip_view")
        imgui.pop_style_color()
        # ---- presets
        theme.section_title(tr("bk.presets"), fa.ICON_FA_STAR)
        avail = imgui.get_content_region_avail().x
        n = len(BACK_PRESETS)
        bw = (avail - 4 * (n - 1)) / float(n)
        for i, k in enumerate(BACK_PRESETS):
            if i:
                imgui.same_line(0, 4)
            if imgui.button("%s##bkp_%s" % (self.BACK_PRESET_ICONS[k], k), imgui.ImVec2(bw, 32)):
                app.pending.append("bkp." + k)
            W.tooltip(tr("bkp." + k) + "\n" + tr("bkp.%s.tip" % k))
        # ---- mode
        if header(tr("bk.mode"), fa.ICON_FA_LAYER_GROUP):
            cols = 2
            bw = (imgui.get_content_region_avail().x - 4) / 2.0
            for i, m in enumerate(BACK_MODES):
                if i % cols:
                    imgui.same_line(0, 4)
                sel = p.bk_mode == m
                if sel:
                    imgui.push_style_color(imgui.Col_.button, theme.v4((0.66, 0.26, 0.80), 1.0))
                if imgui.button("%s  %s##bkm_%s" % (self.BACK_MODE_ICONS[m], tr("bkm." + m), m), imgui.ImVec2(bw, 28)):
                    p.bk_mode = m
                if sel:
                    imgui.pop_style_color()
                W.tooltip(tr("bkm.%s.tip" % m))
            if p.bk_mode in ("mirror", "coin2"):
                p.bk_depth = W.slider("bk_depth", tr("bk.depth"), p.bk_depth, 0.0, 0.35, D.bk_depth, "%.2f mm",
                                      scale=mm, tip=tr("tip.bk_depth"))
            if p.bk_mode == "coin2":
                self.back_cards()
                p.bk_invert = W.checkbox("bk_inv", tr("p.invert"), p.bk_invert)
            if p.bk_mode in ("hollow", "ribs"):
                p.bk_wall = W.slider("bk_wall", tr("bk.wall"), p.bk_wall, 0.4, 20.0, D.bk_wall, "%.1f mm",
                                     tip=tr("tip.bk_wall"))
                p.bk_top = W.slider("bk_top", tr("bk.top"), p.bk_top, 0.4, 10.0, D.bk_top, "%.1f mm",
                                    tip=tr("tip.bk_top"))
            if p.bk_mode == "ribs":
                labels = [tr("bkr." + r) for r in RIB_PATTERNS]
                k = W.segmented("bk_ribs", labels, RIB_PATTERNS.index(p.bk_ribs) if p.bk_ribs in RIB_PATTERNS else 1)
                p.bk_ribs = RIB_PATTERNS[k]
                p.bk_cell = W.slider("bk_cell", tr("bk.cell"), p.bk_cell, 2.0, 60.0, D.bk_cell, "%.1f mm", log=True)
                p.bk_rib = W.slider("bk_rib", tr("bk.rib"), p.bk_rib, 0.4, 8.0, D.bk_rib, "%.1f mm")
                p.bk_rib_angle = W.slider("bk_ang", tr("bk.angle"), p.bk_rib_angle, 0.0, 180.0, 0.0, "%.0f°")
        # ---- fittings
        if header(tr("bk.fittings"), fa.ICON_FA_SCREWDRIVER_WRENCH):
            p.bk_hole = W.checkbox("bk_hole", "%s  %s" % (fa.ICON_FA_KEY, tr("bk.hole")), p.bk_hole, tip=tr("tip.bk_hole"))
            if p.bk_hole:
                imgui.indent(8)
                p.bk_hole_d = W.slider("bk_hole_d", tr("bk.diameter"), p.bk_hole_d, 1.0, 20.0, D.bk_hole_d, "%.1f mm")
                self.pos_sliders("bk_hole", p, "bk_hole_x", "bk_hole_y")
                imgui.unindent(8)
            p.bk_magnet = W.checkbox("bk_mag", "%s  %s" % (fa.ICON_FA_MAGNET, tr("bk.magnet")), p.bk_magnet,
                                     tip=tr("tip.bk_magnet"))
            if p.bk_magnet:
                imgui.indent(8)
                p.bk_mag_d = W.slider("bk_mag_d", tr("bk.diameter"), p.bk_mag_d, 2.0, 60.0, D.bk_mag_d, "%.1f mm")
                p.bk_mag_depth = W.slider("bk_mag_h", tr("bk.recess_depth"), p.bk_mag_depth, 0.2, 10.0,
                                          D.bk_mag_depth, "%.1f mm")
                self.pos_sliders("bk_mag", p, "bk_mag_x", "bk_mag_y")
                imgui.unindent(8)
            p.bk_hang = W.checkbox("bk_hang", "%s  %s" % (fa.ICON_FA_IMAGE_PORTRAIT, tr("bk.hang")), p.bk_hang,
                                   tip=tr("tip.bk_hang"))
            if p.bk_hang:
                imgui.indent(8)
                p.bk_hang_d = W.slider("bk_hang_d", tr("bk.head"), p.bk_hang_d, 3.0, 20.0, D.bk_hang_d, "%.1f mm")
                p.bk_hang_slot = W.slider("bk_hang_s", tr("bk.slot"), p.bk_hang_slot, 1.5, 12.0, D.bk_hang_slot,
                                          "%.1f mm")
                p.bk_hang_len = W.slider("bk_hang_l", tr("bk.slot_len"), p.bk_hang_len, 0.0, 30.0, D.bk_hang_len,
                                         "%.1f mm")
                p.bk_hang_depth = W.slider("bk_hang_h", tr("bk.recess_depth"), p.bk_hang_depth, 0.5, 10.0,
                                           D.bk_hang_depth, "%.1f mm")
                self.pos_sliders("bk_hang", p, "bk_hang_x", "bk_hang_y")
                imgui.unindent(8)
            if W.wide_button("%s  %s" % (fa.ICON_FA_CROSSHAIRS, tr("bk.auto_place")), "bk_place",
                             tip=tr("tip.bk_auto_place")):
                app.pending.append("back_defaults")
        # ---- text
        if header(tr("bk.text_title"), fa.ICON_FA_FONT, default_open=bool(p.bk_text)):
            imgui.set_next_item_width(-1)
            ch, txt = imgui.input_text_with_hint("##bk_text", tr("bk.text_hint"), p.bk_text)
            if ch:
                p.bk_text = txt[:80]
            k = W.segmented("bk_tm", [tr("bk.engrave"), tr("bk.emboss")], 1 if p.bk_text_mode == "emboss" else 0)
            p.bk_text_mode = "emboss" if k == 1 else "engrave"
            p.bk_text_size = W.slider("bk_ts", tr("bk.text_size"), p.bk_text_size, 1.0, 60.0, D.bk_text_size,
                                      "%.1f mm", log=True)
            p.bk_text_depth = W.slider("bk_td", tr("bk.text_depth"), p.bk_text_depth, 0.1, 5.0, D.bk_text_depth,
                                       "%.2f mm")
            self.pos_sliders("bk_text", p, "bk_text_x", "bk_text_y")
            p.bk_text_rot = W.slider("bk_tr", tr("bk.rotation"), p.bk_text_rot, -180.0, 180.0, 0.0, "%.0f°")
        # ---- stand and finish
        if header(tr("bk.finish"), fa.ICON_FA_RULER_VERTICAL, default_open=p.bk_stand or p.bk_chamfer > 0):
            p.bk_stand = W.checkbox("bk_stand", tr("bk.stand"), p.bk_stand, tip=tr("tip.bk_stand"))
            if p.bk_stand:
                imgui.indent(8)
                p.bk_stand_cut = W.slider("bk_sc", tr("bk.stand_cut"), p.bk_stand_cut, 0.0, 40.0, D.bk_stand_cut,
                                          "%.1f mm")
                p.bk_stand_depth = W.slider("bk_sd", tr("bk.stand_depth"), p.bk_stand_depth, 0.0, 40.0,
                                            D.bk_stand_depth, "%.1f mm")
                p.bk_stand_h = W.slider("bk_sh", tr("bk.stand_h"), p.bk_stand_h, 1.0, 120.0, D.bk_stand_h, "%.1f mm",
                                        log=True)
                imgui.unindent(8)
            p.bk_chamfer = W.slider("bk_ch", tr("bk.chamfer"), p.bk_chamfer, 0.0, 3.0, 0.0, "%.2f mm",
                                    tip=tr("tip.bk_chamfer"))
        # ---- info
        res = app.result
        if res is not None and res.zb is not None:
            theme.section_title(tr("bk.info"), fa.ICON_FA_CIRCLE_INFO)
            inf = res.back_info or {}
            st = app.stats or {}
            W.kv_table("##bk_info", [
                (tr("m.total"), "%.2f mm" % st.get("total", 0.0)),
                (tr("bk.pocket"), "%.2f mm" % inf.get("pocket_max_mm", 0.0)),
            ])
            extra = app.back_extra_thickness()
            if inf.get("clamped", 0.0) > 0.002 or extra > 0.05:
                imgui.text_colored(theme.v4(theme.WARN), "%s  %s" % (fa.ICON_FA_TRIANGLE_EXCLAMATION,
                                                                    tr("bk.too_thin", mm=extra)))
                if extra > 0.05 and W.wide_button("%s  %s" % (fa.ICON_FA_ARROW_UP, tr("bk.fit_thick", mm=extra)),
                                                  "bk_fit"):
                    app.pending.append("back_fit_thick")
            if p.bk_mode in ("hollow", "ribs"):
                W.label(tr("bk.print_tip"))
            if inf.get("in_hole"):
                imgui.text_colored(theme.v4(theme.WARN), "%s  %s" % (fa.ICON_FA_TRIANGLE_EXCLAMATION, tr("bk.in_hole")))
                if W.wide_button("%s  %s" % (fa.ICON_FA_CROSSHAIRS, tr("bk.auto_place")), "bk_place2"):
                    app.pending.append("back_defaults")
        imgui.pop_text_wrap_pos()

    def back_cards(self):
        app = self.app
        avail = imgui.get_content_region_avail().x
        sz = (avail - 10) / 2.0
        for i, (key, title, obj, act) in enumerate((("thumb_btex", tr("bk.back_texture"), app.back_tex, "back_tex"),
                                                    ("thumb_bhm", tr("bk.back_height"), app.back_hm, "back_hm"))):
            if i:
                imgui.same_line()
            imgui.begin_group()
            if obj is not None:
                pil = obj.img if key == "thumb_btex" else \
                    Image.fromarray((np.clip(obj.work, 0, 1) * 255).astype(np.uint8), "L")
                if app.ui_textures.get(key + "_obj") is not obj:
                    t = app.ui_textures.pop(key, None)
                    if t is not None:
                        t.release()
                    app.ui_textures[key + "_obj"] = obj
                t = ui_texture(app, key, pil)
                asp = t.size[1] / float(t.size[0])
                ih = min(sz, sz * asp)
                if imgui.image_button("##" + key, imgui.ImTextureRef(t.glo), imgui.ImVec2(ih / asp, ih)):
                    app.pending.append(act)
            else:
                if imgui.button("%s##%s" % (fa.ICON_FA_FILE_IMPORT, key), imgui.ImVec2(sz, sz * 0.6)):
                    app.pending.append(act)
            W.tooltip(tr("bk.click_import"))
            imgui.text_colored(theme.v4(theme.LILAC), title)
            W.label(os.path.basename(obj.path or "-")[:22] if obj is not None else tr("bk.same_as_front"))
            imgui.end_group()
        if app.back_tex is not None or app.back_hm is not None:
            if W.wide_button("%s  %s" % (fa.ICON_FA_ARROW_RIGHT_ARROW_LEFT, tr("bk.use_front")), "bk_front"):
                app.pending.append("back_front")

    # ------------------------------------------------------------------ scene
    def tab_scene(self):
        app, v = self.app, self.app.view
        if header(tr("sec.material"), fa.ICON_FA_GEM):
            avail = imgui.get_content_region_avail().x
            n = len(MATERIALS)
            per = 4
            bw = (avail - (per - 1) * 6) / per
            for i, m in enumerate(MATERIALS):
                if i % per:
                    imgui.same_line(0, 6)
                tint = MATERIAL_DEFS[m][0]
                sel = v.material == m
                imgui.push_style_color(imgui.Col_.button, theme.v4(tuple(c * 0.55 for c in tint), 1.0))
                imgui.push_style_color(imgui.Col_.button_hovered, theme.v4(tuple(c * 0.75 for c in tint), 1.0))
                imgui.push_style_var(imgui.StyleVar_.frame_border_size, 2.0 if sel else 0.0)
                imgui.push_style_color(imgui.Col_.border, theme.v4(theme.PINK))
                if imgui.button("%s##mat_%s" % (tr("mat." + m), m), imgui.ImVec2(bw, 28)):
                    v.material = m
                imgui.pop_style_color(3)
                imgui.pop_style_var()
        if header(tr("sec.light"), fa.ICON_FA_SUN):
            v.lit = W.checkbox("lit", tr("p.lit"), v.lit)
            v.light_int = W.slider("lint", tr("p.light_int"), v.light_int, 0.0, 2.5, 1.1, "%.2f")
            v.ambient = W.slider("amb", tr("p.ambient"), v.ambient, 0.0, 1.0, 0.30, "%.2f")
            v.spec = W.slider("spec", tr("p.spec"), v.spec, 0.0, 3.0, 1.0, "%.2f")
            v.ao = W.slider("ao", tr("p.ao"), v.ao, 0.0, 1.0, 0.6, "%.2f", tip=tr("tip.ao"))
            v.light_phi = W.slider("phi", tr("p.light_phi"), v.light_phi % 360.0, 0.0, 360.0, 125.0, "%.0f°")
            v.light_theta = W.slider("theta", tr("p.light_theta"), v.light_theta, 3.0, 89.0, 48.0, "%.0f°")
        if header(tr("sec.background"), fa.ICON_FA_PALETTE):
            v.bg_mode = W.segmented("bgm", [tr("bg.gradient"), tr("bg.solid")], v.bg_mode)
            for i, (c0, c1) in enumerate(BG_PRESETS):
                if i:
                    imgui.same_line(0, 5)
                if W.color_swatch("bgp%d" % i, c1 if v.bg_mode == 0 else c0, 24,
                                  selected=list(c0) == list(v.bg)):
                    v.bg = list(c0)
                    v.bg2 = list(c1)
            ch, c = imgui.color_edit3(tr("bg.color1") + "##bg1", list(v.bg), imgui.ColorEditFlags_.no_inputs)
            if ch:
                v.bg = list(c)
            if v.bg_mode == 0:
                imgui.same_line()
                ch, c = imgui.color_edit3(tr("bg.color2") + "##bg2", list(v.bg2), imgui.ColorEditFlags_.no_inputs)
                if ch:
                    v.bg2 = list(c)
        if header(tr("sec.display"), fa.ICON_FA_DISPLAY):
            v.wire = W.checkbox("wire", tr("p.wire"), v.wire)
            v.axes = W.checkbox("axes", tr("p.axes"), v.axes)
            v.grid = W.checkbox("grid", tr("p.grid"), v.grid, tip=tr("tip.grid"))
            v.dims = W.checkbox("dims", tr("p.dims"), v.dims)
        if header(tr("sec.camera"), fa.ICON_FA_CAMERA):
            v.fov = W.slider("fov", tr("p.fov"), v.fov, 10.0, 80.0, 32.0, "%.0f°")
            v.turntable = W.checkbox("turn", tr("p.turntable"), v.turntable)
            v.turntable_speed = W.slider("turn_s", tr("p.turntable_speed"), v.turntable_speed, -180.0, 180.0, 25.0,
                                         "%.0f °/s")
            if W.wide_button("%s  %s" % (fa.ICON_FA_CAMERA_ROTATE, tr("act.reset_cam")), "rcam"):
                v.reset_camera()

    # ================================================================== inspector
    def inspector(self):
        app = self.app
        st = app.stats
        p = app.params
        theme.section_title(tr("sec.measures"), fa.ICON_FA_RULER)
        if st:
            vol_cm3 = st["volume"] / 1000.0
            W.kv_table("##meas", [
                (tr("m.width"), "%.2f mm" % st["w"]),
                (tr("m.height"), "%.2f mm" % st["h"]),
                (tr("m.total"), "%.2f mm" % st["total"]),
                (tr("m.relief"), "%.2f mm" % st["relief"]),
                (tr("m.base"), "%.2f mm" % st["base"]),
                (tr("m.volume"), "%.2f cm³" % vol_cm3),
                (tr("m.pla"), "%.1f g" % (vol_cm3 * 1.24), theme.LILAC),
                (tr("m.filament"), "%.2f m" % (st["volume"] / (math.pi * 0.875 ** 2) / 1000.0)),
                (tr("m.silver"), "%.1f g" % (vol_cm3 * 10.49)),
                (tr("m.gold"), "%.1f g" % (vol_cm3 * 19.32)),
            ])
        theme.section_title(tr("sec.mesh"), fa.ICON_FA_CIRCLE_NODES)
        if st:
            ny, nx = st["cells"]
            n = st["tris"]
            hd = app.cfg.hd_nodes
            if st.get("surface"):
                est = min(4_000_000, int(n * (hd / float(max(60, app.params.srf_detail))) ** 2))
                W.kv_table("##mesh", [
                    (tr("m.preview"), "{:,}".format(n).replace(",", ".")),
                    (tr("m.surface"), tr("sample." + app.surface.sample) if getattr(app.surface, "sample", None)
                     else (app.surface.name or "-")),
                    (tr("m.hd_estimate", n=hd), "~{:,}".format(est).replace(",", "."), theme.PINK),
                ])
            else:
                W.kv_table("##mesh", [
                    (tr("m.preview"), "{:,}".format(n).replace(",", ".")),
                    (tr("m.grid"), "%d x %d" % (nx, ny)),
                    (tr("m.hd_estimate", n=hd), "~{:,}".format(int(n * (hd / float(max(nx, ny))) ** 2)).replace(",", "."),
                     theme.PINK),
                ])
        theme.section_title(tr("sec.history"), fa.ICON_FA_CLOCK_ROTATE_LEFT)
        avail = imgui.get_content_region_avail().x
        bw = (avail - 8) / 2
        if W.icon_button("undo_i", "%s %s" % (fa.ICON_FA_ROTATE_LEFT, tr("act.undo")), tr("act.undo") + " (Ctrl+Z)",
                         size=imgui.ImVec2(bw, 0), enabled=app.history.can_undo()):
            app.pending.append("undo")
        imgui.same_line()
        if W.icon_button("redo_i", "%s %s" % (fa.ICON_FA_ROTATE_RIGHT, tr("act.redo")), tr("act.redo") + " (Ctrl+Y)",
                         size=imgui.ImVec2(bw, 0), enabled=app.history.can_redo()):
            app.pending.append("redo")
        W.label(tr("m.history", u=len(app.history.undo_stack), r=len(app.history.redo_stack)))
        theme.section_title(tr("sec.quick_export"), fa.ICON_FA_FILE_EXPORT)
        imgui.push_style_color(imgui.Col_.button, theme.v4((0.62, 0.22, 0.72), 1.0))
        if W.wide_button("%s  %s" % (fa.ICON_FA_CUBES, tr("act.export_dialog")), "exp_dlg", height=32):
            app.show["export"] = True
        imgui.pop_style_color()
        if W.wide_button("%s  %s" % (fa.ICON_FA_PRINT, tr("act.quick_stl")), "exp_stl", tip=tr("tip.quick_stl")):
            app.pending.append("quick_stl")
        if W.wide_button("%s  %s" % (fa.ICON_FA_CAMERA, tr("act.screenshot")), "shot_i"):
            app.pending.append("shot")
