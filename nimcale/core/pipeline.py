# SPDX-License-Identifier: GPL-3.0-or-later
"""Height pipeline: source height map + parameters (+ sculpt layer) -> final plate height field."""
import numpy as np
from scipy import ndimage as ndi

from nimcale.core.images import resize_field
from nimcale.core.orient import Orient
from nimcale.core import shapes, cutout, maskedit


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / max(1e-9, (e1 - e0)), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def fbm(h, w, scale, seed, octaves=4):
    """Fractal value noise in [-1, 1], resolution independent (same lattice for any h, w)."""
    rng = np.random.default_rng(int(seed))
    asp = w / float(max(1, h))
    out = np.zeros((h, w), np.float32)
    amp, tot = 1.0, 0.0
    for o in range(octaves):
        n = max(2.0, scale * (2 ** o))
        gx = int(round(n * (asp if asp >= 1 else 1.0))) + 3
        gy = int(round(n * (1.0 / asp if asp < 1 else 1.0))) + 3
        lat = rng.random((gy, gx), dtype=np.float32) * 2.0 - 1.0
        out += amp * resize_field(lat, (w, h), "bicubic")
        tot += amp
        amp *= 0.5
    return out / tot


def adjust_levels(g, p):
    if p.level_lo != 0.0 or p.level_hi != 1.0:
        lo, hi = p.level_lo, max(p.level_lo + 1e-3, p.level_hi)
        g = np.clip((g - lo) / (hi - lo), 0.0, 1.0)
    if abs(p.gamma - 1.0) > 1e-4:
        g = np.power(np.clip(g, 0.0, 1.0), p.gamma)
    if p.brightness != 0.0 or p.contrast != 1.0:
        g = np.clip((g - 0.5) * p.contrast + 0.5 + p.brightness, 0.0, 1.0)
    return g.astype(np.float32, copy=False)


class Result:
    def __init__(self, hf, sdf, orient, mask_plate=None, info=None):
        self.info = info or {}       # automatic outline: source / background used, coverage
        self.hf = hf                 # plate convention (row 0 = v 0), relief units (0..1 nominal)
        self.sdf = sdf               # plate units, > 0 inside the outline
        self.orient = orient
        self.size = orient.size
        self.mask_plate = mask_plate
        self.zb = None               # back side (core/back.py): absolute z of the back surface, or None = flat
        self.holes = None            # > 0 outside the through holes, or None
        self.back_info = {}
        self.front_holes = None      # interior holes of the precise cutout (mask editor / automatic holes)
        self.edge = sdf              # outline field with the interior holes (bevel / rim / back pockets)
        self.n_holes = 0

    def cut_field(self):
        """> 0 where the piece has material (outline minus every through hole), cached."""
        if self.holes is None:
            return self.sdf
        f = getattr(self, "_cut", None)
        if f is None or getattr(self, "_cut_key", None) != (id(self.sdf), id(self.holes)):
            f = np.minimum(self.sdf, self.holes)
            self._cut, self._cut_key = f, (id(self.sdf), id(self.holes))
        return f

    @property
    def shape(self):
        return self.hf.shape


class Pipeline:
    """Cached height pipeline. compute() for the interactive preview, compute_hd() for exports."""

    SRC_KEYS = ("level_lo", "level_hi", "gamma", "brightness", "contrast", "invert", "threshold",
                "blur", "detail", "detail_radius", "noise_amp", "noise_scale", "noise_seed",
                "outline_src", "bg_mode", "bg_r", "bg_g", "bg_b", "mask_smooth", "mask_grow", "fill_holes",
                "min_island", "keep_largest", "cut_holes", "hole_min")
    TEX_KEYS = ("fit", "sx", "sy", "ox", "oy", "rot")    # only when the outline comes from the texture
    ORIENT_KEYS = ("crop_l", "crop_r", "crop_t", "crop_b", "rot90", "flip_x", "flip_y")
    SHAPE_KEYS = ("cutout", "shape", "shape_cx", "shape_cy", "shape_rx", "shape_ry", "shape_round", "shape_rot",
                  "mask_feather")
    EDGE_KEYS = ("rim_width", "rim_height", "bevel")

    def __init__(self):
        self.cache = {}
        self.last_info = {}
        self.last_holes = None

    def clear(self):
        self.cache.clear()

    @staticmethod
    def _k(p, keys):
        return tuple(getattr(p, k) for k in keys)

    # ------------------------------------------------------------------ source space
    def source_stage(self, raw, p, px_scale, need_mask, alpha=None, tex=None, src_wh=None):
        """raw: image-convention array at the target resolution. px_scale = pixels per original pixel."""
        g = adjust_levels(raw, p)
        mask, info = None, {}
        self.last_holes = None
        if need_mask or p.invert or p.cut_holes:
            if p.cut_holes:
                mask, self.last_holes, info = cutout.object_mask(g, p, px_scale, alpha, tex, src_wh, want_holes=True)
            else:
                mask, info = cutout.object_mask(g, p, px_scale, alpha, tex, src_wh)
            if not mask.any():                 # nothing detected: keep the whole plate instead of nothing
                mask = np.ones_like(mask)
        self.last_info = info
        if p.invert:
            g = ((1.0 - g) * mask).astype(np.float32)
        if p.blur > 0.05:
            g = ndi.gaussian_filter(g, p.blur * px_scale, mode="nearest").astype(np.float32)
        if p.detail > 0.001:
            gb = ndi.gaussian_filter(g, max(0.5, p.detail_radius * px_scale), mode="nearest")
            g = (g + p.detail * (g - gb)).astype(np.float32)
        if p.noise_amp > 0.0005:
            h, w = g.shape
            g = (g + p.noise_amp * fbm(h, w, p.noise_scale, p.noise_seed)).astype(np.float32)
        return g, mask

    # ------------------------------------------------------------------ plate space
    @staticmethod
    def outline_stage(shape_p, mask_p, p, o, px_scale, holes=None, edits=None):
        """(outline sdf, edge field, interior hole field or None, number of holes) in plate space.

        holes: automatic interior holes (source space bool) or None; edits: mask editor layer (source space,
        any resolution) or None. Without both this is exactly the classic outline."""
        h, w = shape_p
        soft = 0.8 + max(0.0, p.mask_feather) * px_scale
        if p.cutout and p.shape == "auto":
            sdf = shapes.mask_sdf(mask_p if mask_p is not None else np.ones((h, w), bool), o.size, soft=soft)
        else:
            X, Y = shapes.plate_coords(h, w, o.size)
            sdf = shapes.shape_sdf(p, X, Y, o.size)
        holes_p = o.apply(holes) if holes is not None and holes.any() else None
        keep_p = remove_p = None
        if maskedit.has_edits(edits):
            k, r = maskedit.planes(edits, (o.src_h, o.src_w))
            keep_p, remove_p = o.apply(k), o.apply(r)
        if holes_p is None and keep_p is None:
            return sdf, sdf, None, 0
        F = maskedit.combine(sdf, o.size, soft, keep_p, remove_p, holes_p)
        if not (F > 0).any():                  # everything removed: ignore the edits instead of an empty piece
            return sdf, sdf, None, 0
        outline, hole_f, n = maskedit.split(F, o.size)
        return outline, F, hole_f, n

    @staticmethod
    def plate_stage(g, mask, p, o, px_scale=1.0, holes=None, edits=None):
        hp = o.apply(g)
        mask_p = o.apply(mask) if mask is not None else None
        sdf, edge, hole_f, n = Pipeline.outline_stage(hp.shape, mask_p, p, o, px_scale, holes, edits)
        hp = Pipeline.edge_stage(hp, edge, p)
        return hp, sdf, mask_p, (edge, hole_f, n)

    @staticmethod
    def _front_result(hf, sdf, o, mask_p, info, extra):
        r = Result(hf, sdf, o, mask_p, info)
        edge, hole_f, n = extra
        r.edge, r.front_holes, r.holes, r.n_holes = edge, hole_f, hole_f, n
        return r

    @staticmethod
    def edge_stage(hp, sdf, p):
        if p.bevel > 1e-4:
            hp = hp * smoothstep(0.0, p.bevel, sdf)
        if p.rim_width > 1e-4 and abs(p.rim_height) > 1e-4:
            prof = p.rim_height * (1.0 - smoothstep(p.rim_width * 0.55, p.rim_width, sdf))
            hp = np.maximum(hp, prof) if p.rim_height > 0 else hp + prof
        return np.clip(hp, 0.0, 4.0).astype(np.float32)

    # ------------------------------------------------------------------ preview
    @staticmethod
    def uses_texture(p, tex):
        return tex is not None and p.cutout and p.shape == "auto" and \
            cutout.resolve_source(p, None, tex) in ("tex_alpha", "tex_color")

    @staticmethod
    def with_back(res, p, back_hm=None):
        """Result with the back side applied (a new Result; the front field is shared)."""
        from nimcale.core import back
        br = back.compute(res, p, back_hm if back.uses_back_image(p) else None)
        r = Result(res.hf, br.sdf, res.orient, res.mask_plate, res.info)
        r.zb, r.back_info = br.zb, br.info
        fh = res.front_holes
        r.holes = br.holes if fh is None else (fh if br.holes is None else np.minimum(fh, br.holes))
        r.front_holes, r.n_holes = fh, res.n_holes
        r.edge = br.sdf if fh is None else np.minimum(br.sdf, fh)
        r.front_sdf = res.sdf
        return r

    def compute(self, hm, p, sculpt=None, sculpt_rev=0, tex=None, back=True, back_hm=None, mask=None, mask_rev=0):
        """mask / mask_rev: mask editor layer (precise cutout) and its revision (cache key)."""
        res = self._compute_front(hm, p, sculpt, sculpt_rev, tex, mask, mask_rev)
        from nimcale.core import back as backmod
        if not back or not backmod.is_active(p):
            return res
        c = self.cache
        kB = (id(res), self._k(p, backmod.KEYS), id(back_hm) if backmod.uses_back_image(p) else None)
        if c.get("kB") != kB:
            c["resB"] = self.with_back(res, p, back_hm)
            c["kB"] = kB
        return c["resB"]

    def _compute_front(self, hm, p, sculpt=None, sculpt_rev=0, tex=None, mask=None, mask_rev=0):
        need_mask = p.cutout and p.shape == "auto"
        edits = mask if maskedit.has_edits(mask) else None
        use_tex = self.uses_texture(p, tex)
        kA = (id(hm), self._k(p, self.SRC_KEYS), need_mask,
              (id(tex), self._k(p, self.TEX_KEYS), self._k(p, self.ORIENT_KEYS)) if use_tex else None)
        c = self.cache
        px = hm.work.shape[1] / float(max(1, hm.orig_size[0]))
        if c.get("kA") != kA:
            h0, w0 = hm.work.shape
            c["gA"], c["mask"] = self.source_stage(hm.work, p, px, need_mask, getattr(hm, "alpha", None),
                                                   tex if use_tex else None, (w0, h0))
            c["holes"] = self.last_holes
            c["info"] = dict(self.last_info)
            c["kA"] = kA
            c.pop("kS", None)
        kS = (kA, id(sculpt), sculpt_rev)
        if c.get("kS") != kS:
            c["gS"] = c["gA"] + sculpt if sculpt is not None else c["gA"]
            c["kS"] = kS
            c.pop("kP", None)
        kM = (id(edits), mask_rev) if edits is not None else None
        kP = (kS, self._k(p, self.ORIENT_KEYS), self._k(p, self.SHAPE_KEYS), self._k(p, self.EDGE_KEYS), kM)
        if c.get("kP") != kP:
            h, w = c["gS"].shape
            o = Orient(p, w, h)
            kO = (kA, self._k(p, self.ORIENT_KEYS), self._k(p, self.SHAPE_KEYS), kM)
            hp = o.apply(c["gS"])
            if c.get("kO") != kO:
                mask_p = o.apply(c["mask"]) if c["mask"] is not None else None
                sdf, edge, hole_f, n = self.outline_stage(hp.shape, mask_p, p, o, px, c.get("holes"), edits)
                c["sdf"], c["mask_p"], c["kO"], c["extra"] = sdf, mask_p, kO, (edge, hole_f, n)
            hf = self.edge_stage(hp, c["extra"][0], p)
            c["res"] = self._front_result(hf, c["sdf"], o, c["mask_p"], c.get("info"), c["extra"])
            c["kP"] = kP
            c["rev"] = c.get("rev", 0) + 1
        return c["res"]

    @property
    def revision(self):
        return self.cache.get("rev", 0)

    # ------------------------------------------------------------------ HD export
    @staticmethod
    def hd_source_dims(hm, p, longest_nodes):
        """Source resolution (w, h) such that the plate's longest side has ~longest_nodes samples."""
        h0, w0 = hm.work.shape
        o = Orient(p, w0, h0)
        ph, pw = o.plate_shape(h0, w0)
        f = float(longest_nodes) / float(max(ph, pw))
        return max(8, int(round(w0 * f))), max(8, int(round(h0 * f))), f

    def compute_hd(self, hm, p, longest_nodes, sculpt=None, method="bicubic", tex=None, back=True, back_hm=None,
                   mask=None):
        res = self._compute_hd_front(hm, p, longest_nodes, sculpt, method, tex, mask)
        from nimcale.core import back as backmod
        if back and backmod.is_active(p):
            res = self.with_back(res, p, back_hm)
        return res

    def _compute_hd_front(self, hm, p, longest_nodes, sculpt=None, method="bicubic", tex=None, mask=None):
        w, h, f = self.hd_source_dims(hm, p, longest_nodes)
        fh, fw = hm.full.shape
        if abs(f - 1.0) < 1e-6:
            raw = hm.work
        elif fw >= w:
            raw = resize_field(hm.full, (w, h), "lanczos" if fw > w else "box")
        else:
            raw = resize_field(hm.full, (w, h), method)
        raw = np.clip(raw, 0.0, 1.0)
        px = w / float(max(1, hm.orig_size[0]))
        need_mask = p.cutout and p.shape == "auto"
        alpha = getattr(hm, "alpha_full", None)
        if alpha is not None:
            alpha = np.clip(resize_field(alpha, (w, h), "bilinear"), 0.0, 1.0)
        h0, w0 = hm.work.shape
        g, mask_src = self.source_stage(raw, p, px, need_mask, alpha, tex if self.uses_texture(p, tex) else None,
                                        (w0, h0))
        info = dict(self.last_info)
        holes = self.last_holes
        if sculpt is not None:
            g = g + (sculpt if sculpt.shape == g.shape else resize_field(sculpt, (w, h), method))
        o = Orient(p, w, h)
        hp, sdf, mask_p, extra = self.plate_stage(g, mask_src, p, o, px, holes, mask)
        return self._front_result(hp, sdf, o, mask_p, info, extra)


def object_mask_plate(hm, p, tex=None):
    """Cleaned object mask in plate convention (for shape fitting) - same detection as the auto outline."""
    px = hm.work.shape[1] / float(max(1, hm.orig_size[0]))
    g = adjust_levels(hm.work, p)
    h0, w0 = g.shape
    m, _ = cutout.object_mask(g, p, px, getattr(hm, "alpha", None), tex, (w0, h0))
    h, w = m.shape
    o = Orient(p, w, h)
    return o.apply(m), o.size


def fit_shape_params(hm, p, shape=None, tex=None):
    shape = shape or p.shape
    m, size = object_mask_plate(hm, p, tex)
    cx, cy, rx, ry = shapes.fit_shape(m, size, shape if shape != "auto" else "ellipse")
    return cx, cy, rx, ry


def cavity_ao(hf, size, depth, radius_frac=0.012, strength=1.0):
    """Cheap ambient occlusion from the height field (cavities get darker)."""
    h, w = hf.shape
    r = max(1.0, radius_frac * max(w, h))
    b = ndi.gaussian_filter(hf, r, mode="nearest")
    k = depth / max(1e-6, radius_frac) * 6.0 * strength
    ao = 1.0 - np.clip((b - hf) * k, 0.0, 0.85)
    return ao.astype(np.float32)
