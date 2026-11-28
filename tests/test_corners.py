"""段階 3-2: 台形補正の手動調整（四隅の編集）の計算。Qt なし。"""

import numpy as np
import pytest

from fakes import FakeObs, fake_platform, synthetic_frame, write_config
from obs_autocrop.app.apply import Applier
from obs_autocrop.app.corners import (current_quad, expected_after_edit, is_edited, measured_quad, recompute,
                                      reset)
from obs_autocrop.app.interaction import AutoInteraction
from obs_autocrop.app.measure import Measurer
from obs_autocrop.app.session import ObsSession
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import StateStore, StoreError
from obs_autocrop.app.verify import Verifier, expected_corners
from obs_autocrop.obsctl.shader_filter import PerspectiveFilter
from obs_autocrop.vision.homography import rect_corners_edge

FRAME = synthetic_frame()


@pytest.fixture
def env(tmp_path):
    cfg = AppConfig.load(write_config(tmp_path))
    store = StateStore(tmp_path / "state")
    rec = Measurer(cfg, fake_platform(tmp_path, frame=FRAME), store, AutoInteraction()).measure().record
    return cfg, store, rec, tmp_path


def test_unedited_expected_equals_r_corners(env):
    _, _, rec, _ = env
    assert not is_edited(rec)
    r = rec.perspective_rect
    assert np.allclose(expected_after_edit(rec), rect_corners_edge(r) - 0.5, atol=1e-6)
    assert np.allclose(expected_corners(rec, CropMode.PERSPECTIVE), rect_corners_edge(r) - 0.5)


def test_recompute_moves_matrix_and_keeps_measured(env):
    _, _, rec, _ = env
    q = np.array(current_quad(rec))
    moved = q.copy()
    moved[0] += (-12.0, -8.0)                           # 左上を外側へ
    new = recompute(rec, moved)
    assert is_edited(new) and new.label.endswith("+corners")
    assert np.allclose(current_quad(new), moved) and np.allclose(measured_quad(new), q)
    assert new.perspective["aspect"] == rec.perspective["aspect"]        # 縦横比は計測時のまま
    assert not np.allclose(new.perspective["matrix"], rec.perspective["matrix"])
    # 動かした角のマーカーは、補正後に R の角より内側（右下）に写るはず
    exp = expected_after_edit(new)
    r_corners = rect_corners_edge(new.perspective_rect) - 0.5
    assert np.allclose(exp[1:], r_corners[1:], atol=1.5) and (exp[0] > r_corners[0]).all()
    assert np.allclose(expected_corners(new, CropMode.PERSPECTIVE), exp)
    back = reset(new)
    assert not is_edited(back) and np.allclose(back.perspective["matrix"], rec.perspective["matrix"], atol=1e-9)
    # 2 回編集しても、計測した四隅は最初のまま
    twice = recompute(new, moved + 3)
    assert np.allclose(measured_quad(twice), q) and twice.label.count("+corners") == 1


def test_recompute_discards_crop_adjustment(env):
    _, _, rec, _ = env
    adj = rec.with_crop(CropMode.PERSPECTIVE, rec.perspective_rect.__class__(800, 100, 1000, 700))
    new = recompute(adj, current_quad(adj))
    assert "rect_measured" not in new.perspective


def test_recompute_requires_perspective(env):
    _, _, rec, _ = env
    from dataclasses import replace
    with pytest.raises(StoreError):
        recompute(replace(rec, perspective=None), [(0, 0)] * 4)


def test_edited_record_verifies_ok_with_obs(env):
    """編集後の行列を OBS（偽物）に適用し、verify が編集後の期待値で OK になる（決定 2）。"""
    cfg, store, rec, tmp = env
    q = np.array(current_quad(rec))
    moved = q + [[-10, -6], [8, -4], [6, 10], [-8, 6]]
    new = recompute(rec, moved)
    store.save_measurement(new)
    obs = FakeObs(size=(1920, 1080), frame=FRAME)
    PerspectiveFilter(obs, obs.source, compile_wait_s=0).install()
    session = ObsSession(cfg, obs, source_adapter=fake_platform(tmp).source_adapter, settle_s=0)
    Applier(cfg, session, store, AutoInteraction()).apply(new, CropMode.PERSPECTIVE, transition=False)
    v = Verifier(cfg, session, store).verify(new, CropMode.PERSPECTIVE)
    assert v.judgement.verdict == "OK", v.judgement
    assert any("手動調整" in w for w in v.warnings)
    # 編集前の期待値（R の四隅）で判定すると NG になる（編集の分だけずれる）
    from obs_autocrop.app.verify import judge, quad_of, redetect
    from obs_autocrop.vision import detect as vdet
    m, _ = redetect(session.capture_full(), vdet.make_detector(), cfg.markers.ids)
    assert judge(rect_corners_edge(new.perspective_rect) - 0.5, quad_of(m)).verdict == "NG"
