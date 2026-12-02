# SPDX-License-Identifier: GPL-3.0-or-later
"""Precise cutout: interior holes, mask editor layer (brush / magic wand / operations), projects, back side."""
import argparse

import numpy as np
import pytest
from PIL import Image

from nimcale.core import back, images, maskedit, mesh as meshmod
from nimcale.core.params import ModelParams
from nimcale.core.pipeline import Pipeline


def make_donut(path, n=320, bg="black", r0=55, r1=140):
    """Ring (donut) height map: the middle is background, so the ring has a real hole."""
    y, x = np.mgrid[0:n, 0:n].astype(np.float32)
    r = np.hypot(x - n / 2 + 0.5, y - n / 2 + 0.5)
    ring = (r > r0) & (r < r1)
    t = np.clip((r - r0) / (r1 - r0), 0, 1)
    h = np.where(ring, 0.35 + 0.45 * np.sqrt(np.clip(1 - (2 * t - 1) ** 2, 0, 1)), 0.0)
    if bg == "white":
        h = np.where(ring, 1.0 - h * 0.8, 1.0)
    Image.fromarray((h * 255).astype(np.uint8), "L").save(path)
    return path


def auto_params(**kw):
    p = ModelParams()
    p.cutout, p.shape, p.mesh_res = True, "auto", 160
    p.update(kw)
    return p


def solid(res, p, cells=None):
    return meshmod.build_solid(res.hf, res.sdf, res.size, p.depth, p.thickness, res=cells or p.mesh_res,
                               zb=res.zb, holes=res.holes)


def assert_watertight(m, genus=None):
    assert meshmod.check_closed(m.F)["watertight"]
    trimesh = pytest.importorskip("trimesh")
    t = trimesh.Trimesh(m.P, m.F, process=False)
    assert t.is_watertight and t.is_winding_consistent and t.volume > 0
    if genus is not None:                      # euler = 2 - 2 * genus for one closed body
        assert t.euler_number == 2 - 2 * genus, t.euler_number
    return t


@pytest.fixture(scope="module")
def donut(tmp_path_factory):
    return images.load_heightmap(make_donut(str(tmp_path_factory.mktemp("d") / "donut.png")))


# ---------------------------------------------------------------------------- defaults stay identical
def test_no_edits_is_identical(hm, coin_params):
    a = Pipeline().compute(hm, coin_params)
    empty = np.zeros(hm.work.shape, np.uint8)
    b = Pipeline().compute(hm, coin_params, mask=empty, mask_rev=3)
    assert b.holes is None and b.n_holes == 0
    assert np.array_equal(a.sdf, b.sdf) and np.array_equal(a.hf, b.hf)


def test_auto_outline_without_option_fills_the_ring(donut):
    res = Pipeline().compute(donut, auto_params())
    assert res.holes is None and res.n_holes == 0
    assert_watertight(solid(res, auto_params()), genus=0)


# ---------------------------------------------------------------------------- holes
def test_auto_holes_make_a_watertight_donut(donut):
    p = auto_params(cut_holes=True)
    res = Pipeline().compute(donut, p)
    assert res.n_holes == 1 and res.holes is not None
    m = solid(res, p)
    t = assert_watertight(m, genus=1)
    # the middle of the plate is empty
    h, w = res.sdf.shape
    assert res.cut_field()[h // 2, w // 2] < 0 and res.sdf[h // 2, w // 2] > 0
    filled = assert_watertight(solid(Pipeline().compute(donut, auto_params()), p), genus=0)
    assert t.volume < filled.volume * 0.95


def test_hole_min_ignores_small_holes(donut):
    res = Pipeline().compute(donut, auto_params(cut_holes=True, hole_min=50.0))
    assert res.n_holes == 0 and res.holes is None


def test_brush_hole_in_a_circle_coin(hm, coin_params):
    layer = np.zeros(hm.work.shape, np.uint8)
    h, w = layer.shape
    maskedit.stamp(layer, w / 2, h / 2, w * 0.08, maskedit.REMOVE)
    maskedit.stamp_segment(layer, (w * 0.3, h * 0.75), (w * 0.7, h * 0.75), w * 0.02, maskedit.REMOVE)
    res = Pipeline().compute(hm, coin_params, mask=layer, mask_rev=1)
    assert res.n_holes == 2
    assert_watertight(solid(res, coin_params), genus=2)


def test_keep_extends_the_shape(hm, coin_params):
    layer = np.zeros(hm.work.shape, np.uint8)
    h, w = layer.shape
    maskedit.stamp_segment(layer, (w / 2, h * 0.02), (w / 2, h * 0.15), w * 0.05, maskedit.KEEP)   # a tab on top
    a = Pipeline().compute(hm, coin_params)
    b = Pipeline().compute(hm, coin_params, mask=layer, mask_rev=1)
    assert (b.sdf > 0).sum() > (a.sdf > 0).sum()
    assert_watertight(solid(b, coin_params), genus=0)


def test_remove_on_the_edge_is_a_notch_not_a_hole(hm, coin_params):
    layer = np.zeros(hm.work.shape, np.uint8)
    h, w = layer.shape
    maskedit.stamp(layer, w / 2, h * 0.03, w * 0.1, maskedit.REMOVE)
    res = Pipeline().compute(hm, coin_params, mask=layer, mask_rev=1)
    assert res.n_holes == 0 and res.holes is None
    assert (res.sdf > 0).sum() < (Pipeline().compute(hm, coin_params).sdf > 0).sum()


def test_everything_removed_keeps_the_piece(hm, coin_params):
    layer = np.full(hm.work.shape, maskedit.REMOVE, np.uint8)
    res = Pipeline().compute(hm, coin_params, mask=layer, mask_rev=1)
    assert (res.sdf > 0).any()


def test_hd_export_of_donut_is_watertight(tmp_path, donut):
    from conftest import export_data
    from nimcale.export.job import ExportJob, ExportOptions
    tex = images.load_texture(make_donut(str(tmp_path / "t.png")))
    p = auto_params(cut_holes=True)
    data = export_data(donut, tex, p)
    job = ExportJob(data, ExportOptions(fmt="stl", path=str(tmp_path / "d.stl"), hd=True, hd_nodes=700))
    job._run_safe()
    assert job.error is None, job.error
    assert job.report["watertight"]
    trimesh = pytest.importorskip("trimesh")
    t = trimesh.load(str(tmp_path / "d.stl"), force="mesh")
    assert t.is_watertight and t.euler_number == 0


def test_hd_export_uses_the_mask_layer(tmp_path, hm, tex, coin_params):
    from conftest import export_data
    from nimcale.export.job import ExportJob, ExportOptions
    layer = np.zeros(hm.work.shape, np.uint8)
    h, w = layer.shape
    maskedit.stamp(layer, w / 2, h / 2, w * 0.1, maskedit.REMOVE)
    data = export_data(hm, tex, coin_params)
    data["mask"] = layer
    job = ExportJob(data, ExportOptions(fmt="stl", path=str(tmp_path / "c.stl"), hd=True, hd_nodes=800))
    job._run_safe()
    assert job.error is None and job.report["watertight"]
    trimesh = pytest.importorskip("trimesh")
    assert trimesh.load(str(tmp_path / "c.stl"), force="mesh").euler_number == 0


# ---------------------------------------------------------------------------- back side + holes
BACKS = {
    "flat": {}, "mirror": dict(bk_mode="mirror"), "hollow": dict(bk_mode="hollow", thickness=0.08),
    "honeycomb": dict(bk_mode="ribs", bk_ribs="honeycomb", thickness=0.08),
    "keychain": dict(bk_hole=True), "chamfer": dict(bk_chamfer=0.6), "stand": dict(bk_stand=True),
    "text": dict(bk_text="OI", thickness=0.06),
}


@pytest.mark.parametrize("name", list(BACKS))
def test_back_side_with_holes_is_watertight(donut, name):
    p = auto_params(cut_holes=True)
    p.update(BACKS[name])
    res = Pipeline().compute(donut, p)
    assert res.n_holes == 1
    if name != "flat":
        assert res.zb is not None
        ins = res.cut_field() > 0
        assert np.all(res.zb[ins] <= res.hf[ins] * p.depth + 1e-6)
    # centred text lands in the ring's hole: it is reported (the user is warned), other fittings are clear
    assert res.back_info.get("in_hole", []) == (["text"] if name == "text" else [])
    assert_watertight(solid(res, p), genus=2 if name == "keychain" else 1)


def test_hollow_back_keeps_a_wall_around_the_hole(donut):
    p = auto_params(cut_holes=True, bk_mode="hollow", thickness=0.08)
    res = Pipeline().compute(donut, p)
    h, w = res.sdf.shape
    fh = res.front_holes
    near_hole = (fh > 0) & (fh < 0.3 * (1.0 / p.size_mm))     # within 0.3 mm of the hole edge
    assert near_hole.any()
    assert np.allclose(res.zb[near_hole], -p.thickness, atol=1e-4)  # full thickness: the wall


def test_fitting_in_a_hole_is_reported_and_moved(donut):
    p = auto_params(cut_holes=True, bk_magnet=True, bk_mag_x=0.0, bk_mag_y=0.0, thickness=0.08)
    res = Pipeline().compute(donut, p)
    assert "magnet" in res.back_info.get("in_hole", [])
    q = p.copy()
    back.default_positions(q, Pipeline().compute(donut, q))
    res2 = Pipeline().compute(donut, q)
    assert "magnet" not in res2.back_info.get("in_hole", [])


# ---------------------------------------------------------------------------- tools
def test_wand_tolerance_and_contiguous():
    img = np.zeros((40, 60), np.float32)
    img[:, :20] = 0.0
    img[:, 20:40] = 0.5
    img[:, 40:] = 0.04                         # close to the left colour but not connected to it
    a = maskedit.wand_region(img, 5, 5, 0.01)
    assert a[:, :20].all() and not a[:, 20:].any()
    b = maskedit.wand_region(img, 5, 5, 0.06)
    assert b[:, :20].all() and not b[:, 40:].any()          # contiguous: the far block is not reached
    c = maskedit.wand_region(img, 5, 5, 0.06, contiguous=False)
    assert c[:, :20].all() and c[:, 40:].all() and not c[:, 20:40].any()
    d = maskedit.wand_region(img, 5, 5, 0.6)
    assert d.all()
    rgb = np.zeros((10, 10, 3), np.float32)
    rgb[..., 0] = 1.0
    rgb[5:, :, 1] = 1.0
    rgb[0, 0] = np.nan
    assert maskedit.wand_region(rgb, 2, 2, 0.1).sum() == 50 - 1
    assert not maskedit.wand_region(rgb, 0, 0, 0.5).any()


def test_layer_resampling_and_planes():
    layer = np.zeros((20, 30), np.uint8)
    layer[5:15, 10:20] = maskedit.REMOVE
    k, r = maskedit.planes(layer, (40, 60))
    assert not k.any() and abs(int(r.sum()) - 400) < 60
    assert maskedit.fit_layer(layer, (40, 60)).shape == (40, 60)
    assert maskedit.planes(None, (4, 4)) == (None, None)


def _app(**kw):
    from nimcale.app import NimcaleApp
    a = argparse.Namespace(texture=None, heightmap=None, project=None)
    for k, v in kw.items():
        setattr(a, k, v)
    app = NimcaleApp(a)
    app.load_initial()
    app.refresh(force=True)
    return app


def test_app_wand_ops_undo_and_project_roundtrip(tmp_path):
    path = make_donut(str(tmp_path / "donut.png"))
    app = _app(heightmap=path)
    assert app.params.shape == "auto" and app.result.n_holes == 0
    # magic wand in the middle of the ring: the background there becomes a hole
    assert app.mask_wand_uv(0.5, 0.5, "remove", tol=0.05, kind="height") > 100
    app.refresh(force=True)
    assert app.result.n_holes == 1 and app.masker.has_edits()
    # undo / redo of the wand
    app.undo()
    app.refresh(force=True)
    assert app.result.n_holes == 0
    app.redo()
    app.refresh(force=True)
    assert app.result.n_holes == 1
    # save / load keeps the mask
    proj = str(tmp_path / "d.nimcale")
    assert app.save_project(proj)
    app2 = _app()
    assert app2.open_project(proj)
    app2.refresh(force=True)
    assert app2.masker.has_edits() and app2.result.n_holes == 1
    assert np.array_equal(app2.masker.layer, app.masker.layer)
    # operations
    assert app2.mask_op("fill_holes")
    app2.refresh(force=True)
    assert app2.result.n_holes == 0
    app2.undo()
    app2.refresh(force=True)
    assert app2.result.n_holes == 1
    before = (app2.result.cut_field() > 0).sum()
    assert app2.mask_op("shrink", 3)
    app2.refresh(force=True)
    assert (app2.result.cut_field() > 0).sum() < before
    assert app2.mask_op("clear")
    app2.refresh(force=True)
    assert not app2.masker.has_edits() and app2.result.n_holes == 0


def test_brush_stroke_through_the_app():
    app = _app()
    n0 = (app.result.cut_field() > 0).sum()
    app.mask_paint_line(0.45, 0.5, 0.55, 0.5, 0.03, "remove")
    app.refresh(force=True)
    assert app.result.n_holes == 1 and (app.result.cut_field() > 0).sum() < n0
    app.undo()
    app.refresh(force=True)
    assert app.result.n_holes == 0


def test_old_projects_load_without_mask(tmp_path):
    app = _app()
    proj = str(tmp_path / "old.nimcale")
    assert app.save_project(proj)
    import json
    import zipfile
    with zipfile.ZipFile(proj) as z:
        meta = json.loads(z.read("project.json"))
        assert "cutout_mask.png" not in z.namelist()
    meta["params"].pop("cut_holes", None)
    meta["params"].pop("hole_min", None)
    p2 = str(tmp_path / "old2.nimcale")
    with zipfile.ZipFile(proj) as zi, zipfile.ZipFile(p2, "w") as zo:
        for n in zi.namelist():
            zo.writestr(n, json.dumps(meta) if n == "project.json" else zi.read(n))
    app2 = _app()
    app2.masker.layer = np.ones(app2.hm.work.shape, np.uint8)
    assert app2.open_project(p2)
    assert app2.masker.layer is None and app2.params.cut_holes is False


def test_surface_cut_uses_the_holes(donut):
    from nimcale.core import surface as srf
    p = auto_params(cut_holes=True)
    res = Pipeline().compute(donut, p, back=False)
    assert srf._cut(res, p) is res.cut_field()
    assert (srf._cut(res, p) > 0).sum() < (res.sdf > 0).sum()
