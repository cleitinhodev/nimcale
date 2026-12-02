# SPDX-License-Identifier: GPL-3.0-or-later
"""Precise cutout: a hand-painted / magic-wand "mask edit" layer on top of the outline.

The layer is a uint8 array in source-image space (row 0 = top, same grid as the working height map):

* 0 = automatic (whatever the outline / shape says),
* 1 = KEEP     (always part of the piece, even outside the outline),
* 2 = REMOVE   (never part of the piece: an interior hole, a notch, a removed background area...).

In plate space the outline field F (> 0 inside) becomes
``F = min(max(min(outline, -sdf(auto holes)), sdf(KEEP)), -sdf(REMOVE))``.
Removed regions that are enclosed by material become *through holes*: the outline itself is kept closed
(``Result.sdf``) and the holes go to ``Result.holes`` (> 0 outside the holes), the same mechanism used by
the keychain hole of the back side, so every mesh stays closed / watertight (hole walls included).
With no edits and automatic holes off nothing changes at all (the default behaviour is identical).
"""
import math

import numpy as np
from scipy import ndimage as ndi

AUTO, KEEP, REMOVE = 0, 1, 2
ACTIONS = ("keep", "remove", "restore")
ACTION_CODE = dict(keep=KEEP, remove=REMOVE, restore=AUTO)
TOOLS = ("brush", "wand")
WAND_SOURCES = ("texture", "height")


# ---------------------------------------------------------------------------- layer helpers
def has_edits(layer):
    return layer is not None and bool(np.any(layer))


def fit_layer(layer, shape):
    """The layer resampled (nearest) to another source grid shape (h, w); None stays None."""
    if layer is None or layer.shape == tuple(shape):
        return layer
    h, w = shape
    lh, lw = layer.shape
    ys = np.clip(((np.arange(h) + 0.5) * lh / h).astype(np.int64), 0, lh - 1)
    xs = np.clip(((np.arange(w) + 0.5) * lw / w).astype(np.int64), 0, lw - 1)
    return np.ascontiguousarray(layer[ys][:, xs])


def planes(layer, shape):
    """(keep, remove) boolean masks of the layer at the source grid `shape` (smooth when upscaled)."""
    if not has_edits(layer):
        return None, None
    if layer.shape == tuple(shape):
        return layer == KEEP, layer == REMOVE
    from nimcale.core.images import resize_field
    h, w = shape
    k = resize_field((layer == KEEP).astype(np.float32), (w, h), "bilinear") > 0.5
    r = resize_field((layer == REMOVE).astype(np.float32), (w, h), "bilinear") > 0.5
    return k, r


def stamp(layer, cx, cy, r, code):
    """Paint a filled disc of radius r (pixels) centred at (cx, cy) with `code` (in place)."""
    h, w = layer.shape
    r = max(0.5, float(r))
    x0, x1 = int(max(0, math.floor(cx - r))), int(min(w, math.ceil(cx + r) + 1))
    y0, y1 = int(max(0, math.floor(cy - r))), int(min(h, math.ceil(cy + r) + 1))
    if x1 <= x0 or y1 <= y0:
        return
    yy, xx = np.mgrid[y0:y1, x0:x1]
    disc = (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r
    layer[y0:y1, x0:x1][disc] = code


def stamp_segment(layer, a, b, r, code):
    """Paint a stroke segment from a to b (pixel coordinates) with a round brush of radius r."""
    (ax, ay), (bx, by) = a, b
    dist = math.hypot(bx - ax, by - ay)
    n = max(1, int(math.ceil(dist / max(0.5, 0.3 * r))))
    for k in range(n + 1):
        t = k / float(n)
        stamp(layer, ax + (bx - ax) * t, ay + (by - ay) * t, r, code)


def wand_region(img, x, y, tol, contiguous=True):
    """Magic wand: pixels whose colour / height is within `tol` (0..1) of the clicked pixel.

    img: (h, w) or (h, w, c) float 0..1 (NaN = no data, never selected). contiguous: only the connected
    area around the click (4-neighbourhood), otherwise every similar pixel of the image (colour range)."""
    a = np.asarray(img, dtype=np.float32)
    if a.ndim == 2:
        a = a[..., None]
    h, w = a.shape[:2]
    xi = int(min(max(round(x), 0), w - 1))
    yi = int(min(max(round(y), 0), h - 1))
    ref = a[yi, xi]
    if np.isnan(ref).any():
        return np.zeros((h, w), bool)
    d = np.sqrt(np.mean((np.nan_to_num(a, nan=1e3) - ref[None, None, :]) ** 2, axis=-1))
    sel = d <= max(0.0, float(tol)) + 1e-6
    if contiguous:
        lab, _ = ndi.label(sel)
        k = lab[yi, xi]
        sel = (lab == k) if k else np.zeros_like(sel)
    return sel


def apply_region(layer, region, action, shape=None):
    """New layer (copy) with `region` set to the action's code."""
    if layer is None:
        layer = np.zeros(shape if shape is not None else region.shape, np.uint8)
    out = layer.copy()
    out[region] = ACTION_CODE[action]
    return out


def bake(layer, cur, new):
    """New layer where the pixels whose final state changes from `cur` to `new` become explicit edits."""
    if layer is None:
        layer = np.zeros(cur.shape, np.uint8)
    out = layer.copy()
    out[new & ~cur] = KEEP
    out[cur & ~new] = REMOVE
    return out


def enclosed_holes(m, min_px=0):
    """Background regions completely enclosed by the mask (interior holes), smaller ones dropped."""
    filled = ndi.binary_fill_holes(m)
    hole = filled & ~m
    if not hole.any() or min_px <= 1:
        return hole
    lab, n = ndi.label(hole)
    sizes = ndi.sum(hole, lab, index=np.arange(1, n + 1))
    keep = np.zeros(n + 1, bool)
    keep[1:] = sizes >= min_px
    return keep[lab]


def remove_specks(m, min_px):
    """Mask without islands smaller than min_px and with holes smaller than min_px filled."""
    out = m.copy()
    lab, n = ndi.label(out)
    if n:
        sizes = ndi.sum(out, lab, index=np.arange(1, n + 1))
        small = np.zeros(n + 1, bool)
        small[1:] = sizes < min_px
        if small[1:].all():
            small[1 + int(np.argmax(sizes))] = False
        out[small[lab]] = False
    hole = ndi.binary_fill_holes(out) & ~out
    lab, n = ndi.label(hole)
    if n:
        sizes = ndi.sum(hole, lab, index=np.arange(1, n + 1))
        small = np.zeros(n + 1, bool)
        small[1:] = sizes < min_px
        out[small[lab]] = True
    return out


# ---------------------------------------------------------------------------- plate space
def combine(sdf, size, soft, keep_p=None, remove_p=None, holes_p=None):
    """Outline field with automatic holes, KEEP and REMOVE applied (all plate convention)."""
    from nimcale.core.shapes import mask_sdf
    F = sdf
    if holes_p is not None and holes_p.any():
        F = np.minimum(F, -mask_sdf(holes_p, size, soft))
    if keep_p is not None and keep_p.any():
        F = np.maximum(F, mask_sdf(keep_p, size, soft))
    if remove_p is not None and remove_p.any():
        F = np.minimum(F, -mask_sdf(remove_p, size, soft))
    return F.astype(np.float32)


def split(F, size):
    """(outline, holes, n_holes): the closed outline (> 0 inside, holes filled) and the hole field
    (> 0 outside the interior holes) of a field F that may contain enclosed holes."""
    inside = F > 0
    if not inside.any():
        return F, None, 0
    hole = ndi.binary_fill_holes(inside) & ~inside
    if not hole.any():
        return F, None, 0
    _, n = ndi.label(hole)
    h, w = F.shape
    cell = max(size[0] / max(1, w - 1), size[1] / max(1, h - 1))
    outline = F.copy()
    outline[hole] = np.maximum(4.0 * cell, -F[hole])     # inside the closed outline (positive)
    return outline.astype(np.float32), F.astype(np.float32), int(n)


def plate_field_to_source(F, orient, h, w):
    """Sample a plate-convention field at every pixel centre of an (h, w) source image (row 0 = top).
    Pixels cropped away get -1 (outside)."""
    from nimcale.core.mesh import sample_nodes
    su = (np.arange(w, dtype=np.float64) + 0.5) / w
    sv = 1.0 - (np.arange(h, dtype=np.float64) + 0.5) / h
    SU, SV = np.meshgrid(su, sv)
    pu, pv = orient.src_to_plate(SU, SV)
    ok = (pu >= 0) & (pu <= 1) & (pv >= 0) & (pv <= 1)
    out = np.full((h, w), -1.0, np.float32)
    if ok.any():
        out[ok] = sample_nodes(F, pu[ok], pv[ok])
    return out
