# SPDX-License-Identifier: GPL-3.0-or-later
"""Nimcale application: model state, actions and the HelloImGui runner."""
import json
import math
import os
import sys
import time
import traceback
import zipfile

import numpy as np
from PIL import Image

from nimcale import APP_NAME, __version__, paths
from nimcale.config import AppConfig
from nimcale.core import images, mesh as meshmod
from nimcale.core.images import border_color
from nimcale.core.params import ModelParams, ViewParams
from nimcale.core.pipeline import Pipeline, cavity_ao, fit_shape_params
from nimcale.i18n import tr
from nimcale import i18n
from nimcale.tools.history import History, Snapshot
from nimcale.tools.sculpt import Sculptor
from nimcale.tools.masktool import MaskTool

DEFAULT_TEX = paths.asset("defaults", "nimcale_textura.png")
DEFAULT_HM = paths.asset("defaults", "nimcale_relevo.webp")


def sample_path(name):
    return paths.asset("samples", name + ".ply")


def coin_defaults(p):
    """The default Nimcale coin look (mix view + object cutout, circular outline)."""
    p.cutout = True
    p.shape = "circle"
    p.depth = 0.045
    p.thickness = 0.035
    p.blur = 0.8
    p.threshold = 0.08
    p.smooth_edge = True
    p.rim_width = 0.0
    p.rim_height = 0.0
    p.bevel = 0.0
    p.size_mm = 40.0
    p.fit = 0
    return p


class NimcaleApp:
    def __init__(self, args, cfg=None):
        self.args = args
        self.cfg = cfg or AppConfig.load()
        self.params = ModelParams()
        self.view = ViewParams()
        self.hm = None
        self.tex = None
        self.back_tex = None             # back side "heads and tails": own texture / height map (None = reuse front)
        self.back_hm = None
        self.surface = None              # imported 3D model (surface layer); None = normal plate / coin
        self.surface_builder = None
        self.surface_result = None
        self._surface_uploaded = None
        self.pipeline = Pipeline()
        self.sculptor = Sculptor()
        self.masker = MaskTool()          # precise cutout: mask editor layer + tool settings
        self.history = History()
        self.result = None
        self.renderer = None
        self.ctx = None
        self.status = ("", 0.0, "info")
        self.project_path = None
        self.dirty = False
        # ui state
        self.tool = "orbit"
        self.show = dict(props=True, inspector=True, export=False, settings=False, about=False, drop=False,
                         progress=False, welcome=False, mask=False)
        self.about_tab = 0
        self.drop_queue = []
        self.drop_pending = None
        self.export_job = None
        self.export_report = None
        self.pending = []
        self.turn_angle = 0.0
        self.last_frame_t = time.time()
        self.fps = 0.0
        self.anim_needed = False
        self.ao = None
        self.ao_rev = -1
        self.field_rev = -1
        self.topo_key = None
        self.topo = None
        self.last_refresh = 0.0
        self.stats = {}
        self.vp_size = (800, 600)
        self.vp_scene = None
        self.render_sig = None
        self.brush_uv = None
        self.running = True
        self.ui_textures = {}
        self.icon_tex = None
        self.gl_failed = None
        self.shape_user_set = False     # True once the user picked a shape / preset / edge setting
        # undo bookkeeping
        self._committed = None
        self._seen_key = None
        self._seen_t = 0.0

    def toggle_sculpt(self, on=None):
        on = (self.tool != "sculpt") if on is None else on
        if on and self.surface is not None:
            self.say(tr("msg.sculpt_plate_only"), "warn")
            on = False
        self.tool = "sculpt" if on else "orbit"
        if on:
            self.props_tab_req = "sculpt"
            self.view.turntable = False

    # ======================================================================== messages
    def say(self, msg, kind="info"):
        self.status = (msg, time.time(), kind)
        if kind == "error":
            self.error_count = getattr(self, "error_count", 0) + 1
        print("[%s] %s" % (kind, msg), flush=True)

    # ======================================================================== loading
    def load_initial(self):
        a = self.args
        tex = a.texture or DEFAULT_TEX
        hm = a.heightmap or DEFAULT_HM
        try:
            self.tex = images.load_texture(tex)
            self.hm = images.load_heightmap(hm)
        except Exception as e:
            self.say(tr("msg.open_error", err=str(e)), "error")
            self.tex = images.load_texture(DEFAULT_TEX)
            self.hm = images.load_heightmap(DEFAULT_HM)
        coin_defaults(self.params)
        self.shape_user_set = False
        if a.heightmap and not a.project:
            self.auto_outline_for_new_image()      # images given on the command line: not the coin
        self.refit_shape(quiet=True)
        if a.project:
            self.open_project(a.project)
        surf = getattr(a, "surface", None)
        if surf:
            if os.path.isfile(surf):
                self.import_surface(surf, commit=False)
            else:
                self.load_sample(surf, commit=False)
        for kv in filter(None, (getattr(a, "set", "") or "").split(",")):   # --set k=v,... (tests / screenshots)
            k, _, v = kv.partition("=")
            cur = getattr(self.params, k, None)
            if cur is not None:
                setattr(self.params, k, (v.lower() in ("1", "true", "yes")) if isinstance(cur, bool) else type(cur)(v))
        self._committed = self.snapshot()
        from nimcale import IS_TEST_BUILD
        if IS_TEST_BUILD:
            self.say(tr("beta.notice"), "warn")

    def auto_outline_for_new_image(self):
        """A new image is not the default coin: follow the object's own outline (detected background)
        and drop the coin-only edge settings - unless the user picked a shape / preset explicitly."""
        p = self.params
        p.cutout = True
        p.shape = "auto"
        p.outline_src, p.bg_mode = "auto", "auto"
        p.rim_width = p.rim_height = p.bevel = 0.0
        p.mask_grow = p.mask_feather = 0.0
        p.keep_largest = False
        p.fill_holes = True

    def mark_shape_choice(self):
        """Called when the user explicitly chooses an outline, preset or edge setting."""
        self.shape_user_set = True

    def refit_shape(self, quiet=False, shape=None):
        p = self.params
        if shape:
            p.shape = shape
        if p.shape == "auto":
            return
        cx, cy, rx, ry = fit_shape_params(self.hm, p, p.shape, tex=self.tex)
        if p.shape == "circle":
            rx = ry = rx * 0.995
        p.shape_cx, p.shape_cy, p.shape_rx, p.shape_ry = cx, cy, rx, ry
        if not quiet:
            self.say(tr("msg.shape_fitted"), "ok")

    def import_texture(self, path, commit=True):
        try:
            t = images.load_texture(path)
        except Exception as e:
            self.say(tr("msg.open_error", err=str(e)), "error")
            return False
        if commit:
            self.commit_now()
        self.tex = t
        self.params.reset_align()
        self.cfg.last_dir = os.path.dirname(os.path.abspath(path))
        self.say(tr("msg.texture_loaded", name=os.path.basename(path), w=t.orig_size[0], h=t.orig_size[1]), "ok")
        self.check_aspect()
        self.dirty = True
        return True

    def import_heightmap(self, path, commit=True):
        try:
            h = images.load_heightmap(path)
        except Exception as e:
            self.say(tr("msg.open_error", err=str(e)), "error")
            return False
        if commit:
            self.commit_now()
        self.hm = h
        self.sculptor.reset()
        self.masker.reset()
        self.params.reset_align()
        self.cfg.last_dir = os.path.dirname(os.path.abspath(path))
        if not getattr(self, "shape_user_set", False):
            self.auto_outline_for_new_image()
        elif self.params.cutout and self.params.shape != "auto":
            self.refit_shape(quiet=True)
        self.say(tr("msg.height_loaded", name=os.path.basename(path), w=h.orig_size[0], h=h.orig_size[1]), "ok")
        if not getattr(self, "shape_user_set", False):
            try:
                from nimcale.core import cutout
                from nimcale.core.pipeline import adjust_levels
                bg = cutout.detect_height_background(adjust_levels(h.work, self.params), h.alpha)
                self.say(tr("msg.auto_outline", bg=tr("bg." + bg)), "info")
            except Exception:
                pass
        self.check_aspect()
        self.dirty = True
        return True

    # ======================================================================== surface layer
    def import_surface(self, path, commit=True, sample=None):
        """Import a 3D model: the texture + relief are applied onto it (the plate settings are kept)."""
        from nimcale.core import surface as srf
        try:
            m = srf.load_surface(path)
        except Exception as e:
            traceback.print_exc()
            self.say(tr("msg.surface_error", err=str(e)), "error")
            return False
        if commit:
            self.commit_now()
        p = self.params
        d = ModelParams()
        for k in ("srf_proj", "srf_axis", "srf_ou", "srf_ov", "srf_scale", "srf_sx", "srf_sy", "srf_lock", "srf_rot",
                  "srf_seam", "srf_tile", "srf_mirror", "srf_use_cut", "srf_fit", "srf_outer", "srf_caps", "srf_up", "srf_rx", "srf_ry", "srf_rz"):
            setattr(p, k, getattr(d, k))
        p.srf_size = round(m.default_size(), 1)
        m.sample = sample
        self.surface = m
        self.surface_builder = None
        if self.tool == "sculpt":
            self.toggle_sculpt(False)
        self.props_tab_req = "surface"
        # a 3D object reads best seen slightly from above and to the side
        self.view.yaw, self.view.pitch, self.view.pan = math.radians(-25.0), math.radians(22.0), [0.0, 0.0]
        self.view.dist = 2.25
        name = tr("sample." + sample) if sample else m.name
        self.say(tr("msg.surface_loaded", name=name, tris=m.n_faces, parts=m.parts), "ok")
        if not m.watertight:
            self.say(tr("msg.surface_open"), "warn")
        if m.decimated:
            self.say(tr("msg.surface_decimated"), "warn")
        self.dirty = True
        return True

    def load_sample(self, name, commit=True):
        path = sample_path(name)
        if not os.path.isfile(path):
            self.say(tr("msg.surface_error", err=name), "error")
            return False
        return self.import_surface(path, commit=commit, sample=name)

    def remove_surface(self):
        """Back to the normal plate / coin: only the 3D model goes away, every other setting is kept (undoable)."""
        if self.surface is None:
            return False
        self.commit_now()
        self.surface = None
        self.surface_result = None
        self.view.reset_camera()
        self.say(tr("msg.surface_removed"), "ok")
        self.dirty = True
        return True

    def update_surface(self, interacting=False):
        if self.surface is None or self.result is None:
            self.surface_result = None
            return None
        from nimcale.core.surface import SurfaceBuilder
        if self.surface_builder is None:
            self.surface_builder = SurfaceBuilder()
        self.surface_result = self.surface_builder.build(self.surface, self.params, self.result)
        return self.surface_result

    # ======================================================================== back side ("Verso")
    def import_back_texture(self, path, commit=True):
        try:
            t = images.load_texture(path)
        except Exception as e:
            self.say(tr("msg.open_error", err=str(e)), "error")
            return False
        if commit:
            self.commit_now()
        self.back_tex = t
        if self.params.bk_mode not in ("coin2",):
            self.params.bk_mode = "coin2"
        self.say(tr("msg.back_texture_loaded", name=os.path.basename(path)), "ok")
        self.dirty = True
        return True

    def import_back_heightmap(self, path, commit=True):
        try:
            h = images.load_heightmap(path)
        except Exception as e:
            self.say(tr("msg.open_error", err=str(e)), "error")
            return False
        if commit:
            self.commit_now()
        self.back_hm = h
        if self.params.bk_mode not in ("coin2",):
            self.params.bk_mode = "coin2"
        self.say(tr("msg.back_height_loaded", name=os.path.basename(path)), "ok")
        self.dirty = True
        return True

    def back_use_front(self):
        """Heads and tails: forget the back images (the back reuses the front, mirrored)."""
        if self.back_tex is None and self.back_hm is None:
            return False
        self.commit_now()
        self.back_tex = self.back_hm = None
        self.dirty = True
        return True

    def flip_view(self):
        """Turn the model around (show the back / the front again)."""
        v = self.view
        v.yaw = (v.yaw + math.pi) % (2 * math.pi)
        if v.yaw > math.pi:
            v.yaw -= 2 * math.pi
        return True

    def showing_back(self):
        return math.cos(self.view.yaw + math.radians(self.turn_angle)) < 0.0

    def back_defaults(self):
        """Place the hole / magnet / hanger / text at sensible spots of the current outline."""
        from nimcale.core import back
        if self.result is not None:
            back.default_positions(self.params, self.result)
        return True

    def back_extra_thickness(self):
        """mm of base thickness missing for the deepest recess (0 when everything fits)."""
        p, res = self.params, self.result
        if res is None or res.zb is None:
            return 0.0
        need = 0.0
        if p.bk_magnet:
            need = max(need, p.bk_mag_depth)
        if p.bk_hang:
            need = max(need, p.bk_hang_depth)
        if p.bk_text.strip() and p.bk_text_mode == "engrave":
            need = max(need, p.bk_text_depth)
        from nimcale.core.back import MIN_GAP_MM
        have = p.thickness * p.size_mm
        return max(0.0, need + MIN_GAP_MM + 0.2 - have)

    def back_preset(self, name):
        from nimcale.core import back
        self.commit_now()
        p = self.params
        d = ModelParams()
        for k in back.KEYS:
            if k.startswith("bk_"):
                setattr(p, k, getattr(d, k))
        mm = max(1e-6, p.size_mm)
        if name == "coin":
            p.bk_mode = "mirror"
        elif name == "keychain":
            p.bk_hole = True
            p.bk_chamfer = 0.4
            p.thickness = max(p.thickness, 2.0 / mm)
        elif name == "magnet":
            p.bk_magnet = True
            p.thickness = max(p.thickness, (p.bk_mag_depth + 1.2) / mm)
        elif name == "wall":
            p.bk_mode = "ribs"
            p.bk_hang = True
            p.thickness = max(p.thickness, (p.bk_hang_depth + 1.0) / mm)
        elif name == "stand":
            p.bk_stand = True
            p.bk_chamfer = 0.0
        elif name == "light":
            p.bk_mode = "hollow"
            p.thickness = max(p.thickness, 2.4 / mm)
        self.back_defaults()
        self.say(tr("msg.back_preset", name=tr("bkp." + name)), "ok")
        self.dirty = True
        return True

    def check_aspect(self):
        if self.tex is None or self.hm is None:
            return
        tw, th = self.tex.size
        hh, hw = self.hm.shape
        ta, pa = tw / float(th), hw / float(hh)
        if abs(ta - pa) / pa > 0.05:
            self.say(tr("msg.aspect_differs", a=ta, b=pa), "warn")

    def handle_drops(self, files):
        from nimcale.core.surface import is_mesh_file
        meshes = [f for f in files if os.path.isfile(f) and is_mesh_file(f)]
        if meshes:
            self.import_surface(meshes[0])
            files = [f for f in files if f not in meshes]
            if not files:
                return
        imgs = [f for f in files if os.path.isfile(f) and images.is_image_file(f)]
        projs = [f for f in files if f.lower().endswith(".nimcale")]
        if projs:
            self.open_project(projs[0])
            return
        if not imgs:
            if files:
                self.say(tr("msg.unsupported", name=os.path.basename(files[0])), "warn")
            return
        if len(imgs) >= 2:
            hm_h = ("height", "altura", "depth", "displace", "disp", "bump", "relevo", "gray", "grey", "cinza",
                    "hm", "z_", "relief", "relieve")
            tx_h = ("textur", "tex", "color", "colour", "cor", "diffuse", "albedo", "base", "foto", "photo")

            def score(f):
                n = os.path.basename(f).lower()
                return sum(h in n for h in hm_h) - sum(h in n for h in tx_h)
            a_, b_ = imgs[0], imgs[1]
            tex_p, hm_p = (b_, a_) if score(a_) > score(b_) else (a_, b_)
            self.commit_now()
            ok1 = self.import_texture(tex_p, commit=False)
            ok2 = self.import_heightmap(hm_p, commit=False)
            if ok1 and ok2:
                self.say(tr("msg.dropped_both", tex=os.path.basename(tex_p), hm=os.path.basename(hm_p)), "ok")
        else:
            self.drop_pending = imgs[0]
            self.show["drop"] = True

    # ======================================================================== precise cutout (mask editor)
    def toggle_mask_editor(self, on=None):
        on = (not self.show["mask"]) if on is None else bool(on)
        self.show["mask"] = on
        if on and self.tool == "sculpt":
            self.toggle_sculpt(False)
        return on

    def front_result(self):
        """Pipeline result of the front (before the back side): outline + interior holes."""
        return self.pipeline.cache.get("res") or self.result

    def mask_orient(self):
        from nimcale.core.orient import Orient
        h, w = self.hm.work.shape
        return Orient(self.params, w, h)

    def mask_brush_px(self):
        """Brush radius in working (source) pixels."""
        return max(0.5, self.masker.radius * max(self.mask_orient().crop_px))

    def mask_final(self):
        """Current final cutout in source space (bool at working resolution, True = material)."""
        from nimcale.core import maskedit
        self.refresh(force=True)
        res = self.front_result()
        F = res.sdf if getattr(res, "front_holes", None) is None else np.minimum(res.sdf, res.front_holes)
        h, w = self.hm.work.shape
        return maskedit.plate_field_to_source(F, res.orient, h, w) > 0

    def mask_source_image(self, kind=None):
        """Image the magic wand compares (source space, working resolution): texture colours or relief."""
        from nimcale.core import cutout
        from nimcale.core.pipeline import adjust_levels
        kind = kind or self.masker.wand_src
        h, w = self.hm.work.shape
        p = self.params
        if kind == "texture" and self.tex is not None:
            key = ("tex", id(self.tex), p.fit, p.sx, p.sy, p.ox, p.oy, p.rot, w, h)
        else:
            key = ("hm", id(self.hm), p.level_lo, p.level_hi, p.gamma, p.brightness, p.contrast, w, h)
        c = getattr(self, "_wand_img", None)
        if c is not None and c[0] == key:
            return c[1]
        if key[0] == "tex":
            img, _ = cutout.texture_in_source(self.tex, p, w, h, w, h)
        else:
            img = adjust_levels(self.hm.work, p)
        self._wand_img = (key, img)
        return img

    def _mask_set(self, layer, msg=None):
        self.commit_now("mask")
        self.masker.set_layer(layer)
        self.dirty = True
        if msg:
            self.say(msg, "ok")
        return True

    def mask_layer_or_new(self):
        from nimcale.core import maskedit
        shape = self.hm.work.shape
        if self.masker.layer is None:
            return np.zeros(shape, np.uint8)
        return maskedit.fit_layer(self.masker.layer, shape)

    def mask_wand(self, x, y, action=None, tol=None, contiguous=None, kind=None):
        """Magic wand at source pixel (x, y): keep / remove / restore the similar area."""
        from nimcale.core import maskedit
        mt = self.masker
        img = self.mask_source_image(kind)
        region = maskedit.wand_region(img, float(x), float(y), mt.tolerance if tol is None else float(tol),
                                      mt.contiguous if contiguous is None else bool(contiguous))
        n = int(region.sum())
        if n == 0:
            self.say(tr("msg.mask_wand_none"), "warn")
            return 0
        act = action or mt.action
        self._mask_set(maskedit.apply_region(self.mask_layer_or_new(), region, act),
                       tr("msg.mask_wand", n="{:,}".format(n).replace(",", "."), act=tr("mk.act_" + act)))
        return n

    def mask_wand_uv(self, u, v, action=None, tol=None, contiguous=None, kind=None):
        """Magic wand at plate uv (0..1, v up) - used by scripts / tests."""
        h, w = self.hm.work.shape
        su, sv = self.mask_orient().plate_to_src(float(u), float(v))
        return self.mask_wand(su * w - 0.5, (1.0 - sv) * h - 0.5, action, tol, contiguous, kind)

    def mask_paint_uv(self, points, radius=None, action=None):
        """Paint a brush stroke through plate uv points [(u, v), ...] (scripts / tests)."""
        mt = self.masker
        if radius is not None:
            mt.radius = float(radius)
        h, w = self.hm.work.shape
        o = self.mask_orient()
        self.commit_now("mask")
        mt.begin((h, w))
        for (u, v) in points:
            su, sv = o.plate_to_src(float(u), float(v))
            mt.stroke_to(su * w - 0.5, (1.0 - sv) * h - 0.5, self.mask_brush_px(), action)
        mt.end()
        self.after_stroke("mask")
        return True

    def mask_paint_line(self, u0, v0, u1, v1, radius=None, action=None, steps=24):
        """Straight brush stroke between two plate uv points (scripts / screenshots)."""
        pts = [(u0 + (u1 - u0) * k / float(steps), v0 + (v1 - v0) * k / float(steps)) for k in range(steps + 1)]
        return self.mask_paint_uv(pts, radius, action)

    def mask_tool(self, tool="brush", action=None):
        """Select the mask editor tool (and action) - scripts / screenshots."""
        self.masker.tool = tool
        if action:
            self.masker.action = action
        return True

    def mask_op(self, name, amount=None):
        """Whole-mask operations: fill_holes, invert, grow, shrink, smooth, despeckle, clear."""
        from scipy import ndimage as ndi
        from nimcale.core import maskedit
        if name == "clear":
            if not self.masker.has_edits():
                return False
            return self._mask_set(None, tr("msg.mask_cleared"))
        cur = self.mask_final()
        px = max(1, int(round(self.masker.op_px if amount is None else float(amount))))
        if name == "fill_holes":
            hole = maskedit.enclosed_holes(cur)
            if not hole.any():
                self.say(tr("msg.mask_no_holes"))
                return False
            new = cur | hole
        elif name == "invert":
            new = ~cur
        elif name == "grow":
            new = ndi.binary_dilation(cur, iterations=px)
        elif name == "shrink":
            new = ndi.binary_erosion(cur, iterations=px, border_value=0)
        elif name == "smooth":
            new = ndi.gaussian_filter(cur.astype(np.float32), px) > 0.5
        elif name == "despeckle":
            new = maskedit.remove_specks(cur, max(4.0, self.params.hole_min / 100.0 * cur.size))
        else:
            raise ValueError(name)
        if not new.any():
            self.say(tr("msg.mask_empty"), "warn")
            return False
        if np.array_equal(new, cur):
            self.say(tr("msg.mask_unchanged"))
            return False
        return self._mask_set(maskedit.bake(self.mask_layer_or_new(), cur, new), tr("msg.mask_op", op=tr("mk." + name)))

    # ======================================================================== undo / redo
    def snapshot(self, label=""):
        return Snapshot(self.params, self.sculptor.layer, self.tex, self.hm, label, self.surface,
                        (self.back_tex, self.back_hm), self.masker.layer)

    def restore(self, s):
        self.params = s.params.copy()
        self.sculptor.layer = s.sculpt
        self.sculptor.rev += 1
        if s.mask is not self.masker.layer:
            self.masker.layer = s.mask
            self.masker.rev += 1
        self.tex = s.tex
        self.hm = s.hm
        self.back_tex, self.back_hm = s.back if s.back is not None else (None, None)
        if s.surface is not self.surface:
            self.surface = s.surface
            self.surface_builder = None
        self._committed = s
        self._seen_key = self.params.key()
        self.dirty = True

    def commit_now(self, label=""):
        """Record the current committed state before an explicit change (import, stroke...)."""
        cur = self.snapshot(label)
        if self._committed is not None and not self._committed.same(cur):
            self.history.push(self._committed)
        elif self._committed is not None:
            self.history.push(self._committed)
        self._committed = cur

    def track_changes(self, interacting):
        """Called every frame: parameter edits become undo steps once they settle."""
        key = self.params.key()
        now = time.time()
        if key != self._seen_key:
            self._seen_key = key
            self._seen_t = now
            self.dirty = True
            return
        if interacting or now - self._seen_t < 0.35:
            return
        cur = self.snapshot()
        if self._committed is not None and not self._committed.same(cur):
            self.history.push(self._committed)
            self._committed = cur

    def after_stroke(self, label="sculpt"):
        cur = self.snapshot(label)
        self.history.push(self._committed)
        self._committed = cur
        self.dirty = True

    def undo(self):
        cur = self.snapshot()
        if not self._committed.same(cur):
            self.history.push(self._committed)
            self._committed = cur
        s = self.history.undo(cur)
        if s is None:
            self.say(tr("msg.nothing_undo"))
            return
        self.restore(s)
        self.say(tr("msg.undone"))

    def redo(self):
        s = self.history.redo(self.snapshot())
        if s is None:
            self.say(tr("msg.nothing_redo"))
            return
        self.restore(s)
        self.say(tr("msg.redone"))

    # ======================================================================== model refresh
    def refresh(self, interacting=False, force=False):
        if self.hm is None:
            return
        now = time.time()
        if interacting and not force and now - self.last_refresh < 0.06:
            return
        res = self.pipeline.compute(self.hm, self.params, self.sculptor.layer, self.sculptor.rev, tex=self.tex,
                                    back=self.surface is None, back_hm=self.back_hm,
                                    mask=self.masker.layer, mask_rev=self.masker.rev)
        self.result = res
        sr = self.update_surface(interacting)
        if self.renderer is None:
            return
        rev = self.pipeline.revision
        p = self.params
        grid_back = res.zb is not None
        tkey = (id(res.sdf), id(res.holes), grid_back, p.mesh_res, p.smooth_edge, res.hf.shape)
        if tkey != self.topo_key:
            hh, ww = res.hf.shape
            nx, ny = meshmod.grid_dims(ww, hh, p.mesh_res)
            cells = meshmod.solid_cells(res.sdf, nx, ny, res.holes)
            if not cells.any():
                cells[:] = True
            topo = meshmod.Topology(cells)
            U, V = topo.node_uv()
            if p.smooth_edge:
                if grid_back:
                    topo.bottom = topo.front[:, ::-1]
                meshmod.snap_boundary(topo, U, V, meshmod.snap_field(res.sdf, res.holes), res.size)
            self.renderer.set_topology(topo, U.astype(np.float32), V.astype(np.float32), res.size, grid_back=grid_back)
            self.topo = topo
            self.topo_key = tkey
            self.update_stats()
        if rev != self.field_rev:
            busy = interacting or self.sculptor.stroking
            if self.ao is None or self.ao.shape != res.hf.shape or (not busy):
                self.ao = cavity_ao(res.hf, res.size, p.depth) if self.view.ao > 0.001 else np.ones_like(res.hf)
                self.ao_rev = rev
            self.renderer.set_field(res.hf, self.ao)
            self.field_rev = rev
            self.update_stats()
        elif self.ao_rev != rev and not interacting and not self.sculptor.stroking:
            self.ao = cavity_ao(res.hf, res.size, p.depth) if self.view.ao > 0.001 else np.ones_like(res.hf)
            self.ao_rev = rev
            self.renderer.set_field(res.hf, self.ao)
        zb = res.zb if self.surface is None else None
        if zb is not getattr(self, "_zb_uploaded", None):
            if zb is not None:
                ao_b = cavity_ao(-zb, res.size, 1.0) if self.view.ao > 0.001 else None
                mode = 1 if p.bk_mode == "mirror" else (2 if (p.bk_mode == "coin2" and self.back_tex is not None) else
                                                         (1 if p.bk_mode == "coin2" else 0))
                self.renderer.set_back(zb, ao_b, mode, p.bk_depth if p.bk_mode in ("mirror", "coin2") else 0.03)
            else:
                self.renderer.set_back(None)
            self._zb_uploaded = zb
            self.update_stats()
        if self.back_tex is not getattr(self, "_back_tex_uploaded", None):
            self.renderer.set_back_texture(self.back_tex.img if self.back_tex is not None else None)
            self._back_tex_uploaded = self.back_tex
        if sr is not self._surface_uploaded:
            self.renderer.set_surface(sr)
            self._surface_uploaded = sr
            self.update_stats()

    def upload_texture(self):
        if self.renderer is None or self.tex is None:
            return
        if getattr(self, "_tex_uploaded", None) is not self.tex:
            self.renderer.set_texture(self.tex.img, border_color(self.tex.img))
            self._tex_uploaded = self.tex
            self.ui_textures.pop("thumb_tex", None)
        if getattr(self, "_hm_thumb", None) is not self.hm:
            self.ui_textures.pop("thumb_hm", None)
            self._hm_thumb = self.hm

    def update_stats(self):
        res, p = self.result, self.params
        if self.surface_result is not None:
            sr = self.surface_result
            lo, hi = sr.bounds()
            ext = hi - lo
            vol = abs(meshmod.volume(sr.P, sr.F))
            hmax = float(sr.h_v.max()) if len(sr.h_v) else 0.0
            self.stats = dict(w=float(ext[0]), h=float(ext[1]), depth_mm=float(ext[2]), relief=hmax * p.depth * p.size_mm,
                              base=0.0, total=float(ext[2]), volume=vol, tris=sr.n_tris, cells=(0, 0),
                              surface=True, bbox=None)
            return
        if res is None or self.topo is None:
            return
        sw, sh = res.size
        inside = res.sdf > 0
        if res.zb is None and res.holes is not None:
            inside = inside & (res.holes > 0)
        if not inside.any():
            inside = np.ones_like(inside)
        rows = np.flatnonzero(inside.any(1))
        cols = np.flatnonzero(inside.any(0))
        hh, ww = inside.shape
        x0, x1 = cols[0] / (ww - 1) * sw, cols[-1] / (ww - 1) * sw
        y0, y1 = rows[0] / (hh - 1) * sh, rows[-1] / (hh - 1) * sh
        hmax = float(res.hf[inside].max()) if inside.any() else 0.0
        mm = p.size_mm
        area_frac = float(inside.mean())
        mean_h = float(res.hf[inside].mean()) if inside.any() else 0.0
        vol = area_frac * sw * sh * (p.thickness + mean_h * p.depth) * mm ** 3   # mm^3
        zmin = -p.thickness
        if res.zb is not None:
            solid = inside if res.holes is None else (inside & (res.holes > 0))
            th = (res.hf * np.float32(p.depth) - res.zb)[solid]
            vol = float(th.sum()) * (sw / max(1, ww - 1)) * (sh / max(1, hh - 1)) * mm ** 3
            zmin = float(res.zb[solid].min()) if solid.any() else zmin
        self.stats = dict(w=(x1 - x0) * mm, h=(y1 - y0) * mm, relief=hmax * p.depth * mm,
                          base=p.thickness * mm, total=(hmax * p.depth - zmin) * mm,
                          volume=vol, tris=getattr(self.renderer, "n_tris", 0),
                          cells=self.topo.cells.shape, back=res.zb is not None,
                          bbox=((x0 - sw / 2, y0 - sh / 2, zmin), (x1 - sw / 2, y1 - sh / 2,
                                                                hmax * p.depth)))

    # ======================================================================== scene / rendering
    def scene(self, t):
        res = self.result
        anim = self.cfg.anim_bg
        brush = None
        if self.tool == "sculpt" and self.brush_uv is not None:
            brush = (self.brush_uv[0], self.brush_uv[1], self.sculptor.radius, 1.0)
        bb = self.stats.get("bbox")
        return dict(params=self.params, view=self.view, size=res.size, orient=res.orient, time=t,
                    surface=self.surface_result is not None,
                    back=res.zb is not None and self.surface_result is None,
                    z0=bb[0][2] if bb else -self.params.thickness,
                    anim_bg=anim, brush=brush, bbox=self.stats.get("bbox"),
                    grid_step=10.0 / max(1.0, self.params.size_mm))

    def screenshot(self, path=None, scale=1, transparent=False):
        if self.renderer is None or self.result is None:
            return None
        if path is None:
            path = paths.unique_path(paths.output_dir("screenshots"), "nimcale", "png")
        w, h = self.vp_size
        try:
            img = self.renderer.render_offscreen(self.scene(0.0), int(w * scale), int(h * scale),
                                                 transparent=transparent, extra_yaw=math.radians(self.turn_angle))
            img.save(path)
            self.say(tr("msg.screenshot_saved", path=path), "ok")
            return path
        except Exception as e:
            self.say(tr("msg.screenshot_error", err=str(e)), "error")
            return None

    def export_gif(self, path, frames=48, size=480, progress=None):
        imgs = []
        s = self.scene(0.0)
        for k in range(frames):
            img = self.renderer.render_offscreen(s, size, size, extra_yaw=2 * math.pi * k / frames)
            imgs.append(img.convert("P", palette=Image.ADAPTIVE, colors=255))
            if progress:
                progress((k + 1) / frames)
        imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=int(4000 / frames), loop=0,
                     optimize=True, disposal=2)
        return path

    # ======================================================================== projects
    def save_project(self, path):
        try:
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
                meta = dict(app=APP_NAME, version=__version__, params=self.params.to_dict(),
                            back_names=[os.path.basename(getattr(self.back_tex, "path", "") or ""),
                                        os.path.basename(getattr(self.back_hm, "path", "") or "")],
                            view=self.view.to_dict(), texture_name=os.path.basename(self.tex.path or "texture.png"),
                            heightmap_name=os.path.basename(self.hm.path or "heightmap.png"),
                            tex_orig=list(self.tex.orig_size), hm_orig=list(self.hm.orig_size))
                z.writestr("project.json", json.dumps(meta, indent=2, ensure_ascii=False))
                import io
                b = io.BytesIO()
                self.tex.img.save(b, "PNG")
                z.writestr("texture.png", b.getvalue())
                b = io.BytesIO()
                np.save(b, self.hm.full.astype(np.float32))
                z.writestr("heightmap.npy", b.getvalue())
                if getattr(self.hm, "alpha_full", None) is not None:
                    b = io.BytesIO()
                    np.save(b, self.hm.alpha_full.astype(np.float32))
                    z.writestr("heightmap_alpha.npy", b.getvalue())
                if self.surface is not None:
                    b = io.BytesIO()
                    sm = self.surface
                    extra = dict(corner_uv=sm.corner_uv) if sm.corner_uv is not None else {}
                    np.savez_compressed(b, V=sm.V, F=sm.F, unit=np.array([sm.unit]), **extra)
                    z.writestr("surface.npz", b.getvalue())
                    z.writestr("surface.json", json.dumps(dict(name=sm.name, up=sm.up, parts=sm.parts,
                                                               sample=getattr(sm, "sample", None))))
                if self.sculptor.has_edits():
                    b = io.BytesIO()
                    np.save(b, self.sculptor.layer.astype(np.float32))
                    z.writestr("sculpt.npy", b.getvalue())
                if self.masker.has_edits():
                    b = io.BytesIO()
                    Image.fromarray(self.masker.layer.astype(np.uint8), "L").save(b, "PNG")
                    z.writestr("cutout_mask.png", b.getvalue())
                if self.back_tex is not None:
                    b = io.BytesIO()
                    self.back_tex.img.save(b, "PNG")
                    z.writestr("back_texture.png", b.getvalue())
                if self.back_hm is not None:
                    b = io.BytesIO()
                    np.save(b, self.back_hm.full.astype(np.float32))
                    z.writestr("back_heightmap.npy", b.getvalue())
            self.project_path = path
            self.dirty = False
            self.cfg.add_recent(path)
            self.say(tr("msg.project_saved", name=os.path.basename(path)), "ok")
            return True
        except Exception as e:
            self.say(tr("msg.project_error", err=str(e)), "error")
            return False

    def open_project(self, path):
        import io
        try:
            with zipfile.ZipFile(path, "r") as z:
                meta = json.loads(z.read("project.json").decode("utf-8"))
                tex_img = Image.open(io.BytesIO(z.read("texture.png")))
                tex_img.load()
                hm_arr = np.load(io.BytesIO(z.read("heightmap.npy")))
                sculpt = np.load(io.BytesIO(z.read("sculpt.npy"))) if "sculpt.npy" in z.namelist() else None
                hm_alpha = np.load(io.BytesIO(z.read("heightmap_alpha.npy"))) \
                    if "heightmap_alpha.npy" in z.namelist() else None
                back_tex = back_hm = None
                names = z.namelist()
                cut_mask = None
                if "cutout_mask.png" in names:        # precise cutout (1.3+); older projects have none
                    mi = Image.open(io.BytesIO(z.read("cutout_mask.png")))
                    mi.load()
                    cut_mask = np.clip(np.asarray(mi.convert("L"), dtype=np.uint8), 0, 2)
                bn = meta.get("back_names", ["", ""])
                if "back_texture.png" in names:
                    bi = Image.open(io.BytesIO(z.read("back_texture.png")))
                    bi.load()
                    back_tex = images.TextureImage(bi.convert("RGB"), bi.size, bn[0] if bn else "")
                if "back_heightmap.npy" in names:
                    ba = np.load(io.BytesIO(z.read("back_heightmap.npy")))
                    back_hm = images.HeightImage(ba, ba.shape[::-1], bn[1] if len(bn) > 1 else "")
                surf = None
                if "surface.npz" in z.namelist():
                    from nimcale.core.surface import SurfaceModel
                    npz = np.load(io.BytesIO(z.read("surface.npz")))
                    sj = json.loads(z.read("surface.json").decode("utf-8")) if "surface.json" in z.namelist() else {}
                    surf = SurfaceModel(npz["V"], npz["F"], npz["corner_uv"] if "corner_uv" in npz.files else None,
                                        sj.get("name", "surface"), parts=sj.get("parts", 1), unit=float(npz["unit"][0]))
                    surf.up = sj.get("up", "z")
                    surf.sample = sj.get("sample")
            self.commit_now()
            self.tex = images.TextureImage(tex_img.convert("RGB"), tuple(meta.get("tex_orig", tex_img.size)),
                                           meta.get("texture_name", ""))
            self.hm = images.HeightImage(hm_arr, tuple(meta.get("hm_orig", hm_arr.shape[::-1])),
                                         meta.get("heightmap_name", ""), hm_alpha)
            self.shape_user_set = True
            self.params = ModelParams.from_dict(meta.get("params", {}))
            self.view.update(meta.get("view", {}))
            self.sculptor.layer = sculpt.astype(np.float32) if sculpt is not None else None
            self.sculptor.rev += 1
            self.masker.set_layer(cut_mask)
            self.surface = surf
            self.surface_builder = None
            self.back_tex, self.back_hm = back_tex, back_hm
            self.project_path = path
            self.dirty = False
            self.cfg.add_recent(path)
            self._committed = self.snapshot()
            self._seen_key = self.params.key()
            self.say(tr("msg.project_opened", name=os.path.basename(path)), "ok")
            return True
        except Exception as e:
            traceback.print_exc()
            self.say(tr("msg.project_error", err=str(e)), "error")
            return False

    def save_alignment(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.params.align_dict(), f, indent=2)
        self.say(tr("msg.align_saved", name=os.path.basename(path)), "ok")

    def load_alignment(self, path):
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        self.commit_now()
        # placa3d files have no "fit"/"rot": they were calibrated with "stretch" and no rotation
        a = dict(fit=0, sx=1.0, sy=1.0, ox=0.0, oy=0.0, rot=0.0)
        for k in a:
            if k in d:
                a[k] = int(d[k]) if k == "fit" else float(d[k])
        self.params.update(a)
        self.say(tr("msg.align_loaded", name=os.path.basename(path)), "ok")

    def reset_all(self):
        self.commit_now()
        self.surface = None
        self.back_tex = self.back_hm = None
        self.params = coin_defaults(ModelParams())
        self.shape_user_set = False
        self.refit_shape(quiet=True)
        self.view = ViewParams()
        self.sculptor.reset()
        self.masker.reset()
        self.say(tr("msg.reset_all"))

    def export_data(self):
        return dict(hm=self.hm, tex=self.tex, params=self.params.copy(),
                    sculpt=self.sculptor.layer.copy() if self.sculptor.layer is not None else None,
                    preview_result=self.result, outcol=border_color(self.tex.img), mix=self.view.mix,
                    surface=self.surface, surface_result=self.surface_result,
                    back_tex=self.back_tex, back_hm=self.back_hm,
                    mask=self.masker.layer.copy() if self.masker.has_edits() else None)
