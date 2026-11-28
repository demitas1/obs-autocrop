"""段階 3-4: カメラのプレビュー → 計測 → 計測結果の表示、マーカーの生成（pytest-qt、偽物のカメラ）。"""

import pytest

pytest.importorskip("pytestqt")

from fakes import fake_platform, synthetic_frame, write_config         # noqa: E402
from obs_autocrop.gui import dialogs                                    # noqa: E402
from obs_autocrop.gui.app import main as gui_main                       # noqa: E402
from obs_autocrop.gui.state import State                                # noqa: E402

FRAME = synthetic_frame()


def start(qtbot, tmp_path, *, running=False):
    plat = fake_platform(tmp_path, running=running, frame=FRAME)
    win = gui_main(config_path=write_config(tmp_path), platform=plat, state_dir=tmp_path / "state",
                   connect=lambda c: None, run=False, poll_ms=60000, settle_s=0)
    qtbot.addWidget(win)
    return win, win._controller, plat


def test_preview_shows_markers_and_stops(qtbot, tmp_path):
    win, c, plat = start(qtbot, tmp_path)
    assert c.state == State.IDLE
    win.preview_btn.click()
    assert c.state == State.PREVIEWING and win.preview_btn.text() == "プレビュー停止"
    qtbot.waitUntil(lambda: "マーカー 4/4" in win.camera_view.badge, timeout=5000)
    assert "計測できます" in win.camera_view.badge and win.camera_view.image is not None
    assert any(o.text == "外側の四隅" for o in win.camera_view.overlays)
    win.preview_btn.click()
    qtbot.waitUntil(lambda: c.state == State.IDLE and c.camera is None, timeout=5000)
    assert "プレビューを止めました" in win.log_view.toPlainText()
    c.shutdown()


def test_measure_from_preview_releases_camera_first(qtbot, tmp_path):
    win, c, plat = start(qtbot, tmp_path)
    win.preview_btn.click()
    qtbot.waitUntil(lambda: "4/4" in win.camera_view.badge, timeout=5000)
    win.buttons["measure"].click()
    qtbot.waitUntil(lambda: c.state == State.MEASURED, timeout=10000)
    assert c.camera is None and c.record is not None and c.record.perspective is not None
    assert c.store.load_measurement() == c.record
    assert win.tabs.currentIndex() == 1 and win.measured_view.image is not None
    log = win.log_view.toPlainText()
    assert "プレビューを止めて" in log and "台形補正: R" in log and "計測しました" in log
    assert win.crop() == c.record.perspective_rect                         # 台形補正のモード: R
    win.measured_mode.setCurrentIndex(1)                                    # 補正の予測
    assert win.measured_view.overlays[0].text.startswith("R（OBS で映す範囲）")
    assert "予測" in win.measured_info.text()
    assert win.corner_editor.image is not None                             # 台形補正のタブの背景も入る
    c.shutdown()


def test_measure_without_preview_and_restart_shows_record(qtbot, tmp_path):
    win, c, plat = start(qtbot, tmp_path)
    win.buttons["measure"].click()
    assert c.state == State.MEASURING
    qtbot.waitUntil(lambda: c.state == State.MEASURED, timeout=10000)
    c.shutdown()
    win2, c2, _ = start(qtbot, tmp_path)                                    # 次の起動では画像付きで表示される
    assert c2.state == State.MEASURED and win2.measured_view.image is not None
    assert "計測時の画像がありません" not in win2.log_view.toPlainText()
    c2.shutdown()


def test_preview_refused_when_obs_running(qtbot, tmp_path):
    win, c, plat = start(qtbot, tmp_path, running=True)
    qtbot.waitUntil(lambda: "接続できません" in win.log_view.toPlainText(), timeout=5000)   # 接続に失敗した
    c.poll.stop()
    c.on_action("preview")
    assert c.camera is None and c.state == State.IDLE
    assert "カメラを開けません" in win.log_view.toPlainText()
    c.shutdown()


def test_measure_error_returns_to_idle(qtbot, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(dialogs, "show_error", lambda parent, code, msg, hint="": shown.append((code, msg)))
    win, c, plat = start(qtbot, tmp_path)
    plat.capture_backend.frame = FRAME * 0 + 255                            # マーカーが写っていない
    c.measure()
    qtbot.waitUntil(lambda: bool(shown), timeout=10000)
    assert c.state == State.IDLE and shown[0][0] == 5 and "4 枚揃ったフレーム" in shown[0][1]
    c.shutdown()


def test_make_markers(qtbot, tmp_path):
    win, c, _ = start(qtbot, tmp_path)
    c.make_markers(25, 300, tmp_path / "mk")
    qtbot.waitUntil(lambda: "等倍" in win.log_view.toPlainText(), timeout=5000)
    assert (tmp_path / "mk").exists() and any((tmp_path / "mk").glob("*.pdf"))
    assert c.state == State.IDLE
    c.shutdown()
