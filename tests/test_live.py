"""段階 3-4: カメラのライブプレビュー（app/live.py）とマーカーの生成（app/markers.py）。Qt なし。"""

import cv2
import numpy as np
import pytest

from fakes import fake_platform, synthetic_frame, write_config
from obs_autocrop.app import markers as amk
from obs_autocrop.app.interaction import AutoInteraction
from obs_autocrop.app.live import LivePreview, analyze
from obs_autocrop.app.measure import Measurer
from obs_autocrop.app.settings import AppConfig
from obs_autocrop.app.store import StateStore
from obs_autocrop.models import ObsRunning
from obs_autocrop.vision import detect as vdet

FRAME = synthetic_frame()


@pytest.fixture
def env(tmp_path):
    return AppConfig.load(write_config(tmp_path)), StateStore(tmp_path / "state"), tmp_path


def test_analyze_finds_outer_quad_like_measure(env):
    cfg, store, tmp = env
    det = vdet.make_detector()
    small, info = analyze(FRAME, det, (0, 1, 2, 3), display_max_w=960)
    assert small.shape[1] == 960 and info.scale == pytest.approx(0.5)
    assert info.ready and info.found == [0, 1, 2, 3] and info.summary() == "マーカー 4/4"
    m, _ = vdet.measure([FRAME], det, min_valid=1)
    expect = [m.corners[m.positions[p]] for p in ("top-left", "top-right", "bottom-right", "bottom-left")]
    assert np.abs(np.array(info.quad) - np.array(expect)).max() < 0.5     # 計測と同じ角（縮小なしの 1920 幅）


def test_analyze_downscaled_detection_maps_back(env):
    big = cv2.resize(FRAME, (3840, 2160), interpolation=cv2.INTER_CUBIC)
    _, info = analyze(big, vdet.make_detector(), (0, 1, 2, 3))           # 1920 幅に縮小して検出
    _, ref = analyze(FRAME, vdet.make_detector(), (0, 1, 2, 3))
    assert info.ready and info.scale == pytest.approx(1280 / 3840)
    got = (np.array(info.quad) + 0.5) / 2 - 0.5                           # 4K の座標 → 1920 の座標
    assert np.abs(got - np.array(ref.quad)).max() < 1.0


def test_analyze_reports_missing_marker():
    img = FRAME.copy()
    _, ref = analyze(FRAME, vdet.make_detector(), (0, 1, 2, 3))
    x, y = (int(v) for v in ref.markers[2][0].mean(axis=0))
    img[y - 80:y + 80, x - 80:x + 80] = 255                                # ID 2 を隠す
    _, info = analyze(img, vdet.make_detector(), (0, 1, 2, 3))
    assert not info.ready and info.missing == [2] and "見つからない ID 2" in info.summary()


def test_live_preview_runs_and_releases(env):
    cfg, store, tmp = env
    plat = fake_platform(tmp, frame=FRAME)
    got = []
    LivePreview(cfg, plat, store, AutoInteraction(), fps=100).run(lambda: len(got) >= 3,
                                                                   lambda img, info: got.append(info))
    assert len(got) == 3 and all(i.ready for i in got)
    # 解放したあとは計測でカメラを開ける
    assert Measurer(cfg, plat, store, AutoInteraction()).measure().record.perspective is not None


def test_live_preview_refuses_when_obs_running(env):
    cfg, store, tmp = env
    with pytest.raises(ObsRunning):
        LivePreview(cfg, fake_platform(tmp, running=True, frame=FRAME), store, AutoInteraction()).run(
            lambda: True, lambda *a: None)


def test_markers_generate(tmp_path):
    res = amk.generate(None, 20, 300, tmp_path / "m")
    assert set(res.files) == {"pdf", "id0", "id1", "id2", "id3"} and all(p.exists() for p in res.files.values())
    assert "要求 20mm" in res.lines()[0]
