"""段階 3-5: OBS の起動・接続、適用・確認・配置・元に戻す、フィルタ、シーンファイル、出力のプレビュー（pytest-qt、偽物）。"""

import shutil
from pathlib import Path

import pytest

pytest.importorskip("pytestqt")

from fakes import FakeObs, fake_platform, synthetic_frame, write_config   # noqa: E402
from obs_autocrop.app.interaction import AutoInteraction                  # noqa: E402
from obs_autocrop.app.measure import Measurer                             # noqa: E402
from obs_autocrop.app.settings import AppConfig                           # noqa: E402
from obs_autocrop.app.store import StateStore                             # noqa: E402
from obs_autocrop.gui import dialogs                                      # noqa: E402
from obs_autocrop.gui.app import main as gui_main                         # noqa: E402
from obs_autocrop.gui.state import State                                  # noqa: E402
from obs_autocrop.obsctl.shader_filter import PerspectiveFilter          # noqa: E402

FRAME = synthetic_frame()
FIXTURE = Path(__file__).parent / "fixtures" / "scene_collection.json"


def fake_obs(perspective=True):
    obs = FakeObs(size=(1920, 1080), canvas=(3840, 2160), frame=FRAME,
                  crop={"relative": True, "left": 0, "top": 0, "right": 0, "bottom": 0})
    if perspective:
        PerspectiveFilter(obs, obs.source, compile_wait_s=0).install()
    return obs


@pytest.fixture
def asked(monkeypatch):
    """確認ダイアログ: 種類を記録して「はい」。エラーダイアログも記録する。"""
    log = {"ask": [], "error": []}

    def ask(parent, policy, kind, title, message, detail="", ok_text="実行", allow_skip=True):
        log["ask"].append(kind)
        return True
    monkeypatch.setattr(dialogs, "ask", ask)
    monkeypatch.setattr(dialogs, "show_error", lambda p, code, msg, hint="": log["error"].append((code, msg)))
    return log


def start(qtbot, tmp_path, obs, *, running=True, measured=True, scene=None):
    cfgp = write_config(tmp_path)
    plat = fake_platform(tmp_path, collection=scene, running=False, frame=FRAME)
    if measured:
        Measurer(AppConfig.load(cfgp), plat, StateStore(tmp_path / "state"), AutoInteraction()).measure()
    plat.obs_process.running = running
    win = gui_main(config_path=cfgp, platform=plat, state_dir=tmp_path / "state", connect=lambda c: obs,
                   run=False, poll_ms=100, settle_s=0)
    qtbot.addWidget(win)
    c = win._controller
    c.obs_preview_fps = 20
    return win, c, plat


def connected(qtbot, c):
    qtbot.waitUntil(lambda: c.state == State.CONNECTED, timeout=5000)


def test_launch_obs_connects_and_previews_output(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs, running=False)
    assert c.state == State.MEASURED
    win.buttons["launch_obs"].click()
    connected(qtbot, c)
    assert asked["ask"] == ["launch_obs"] and len(plat.obs_process.launched) == 1
    qtbot.waitUntil(lambda: win.obs_view.image is not None and "fps" in win.obs_info.text(), timeout=5000)
    assert win.tabs.currentIndex() == 2 and "OBS の出力 1920×1080" in win.obs_info.text()
    c.shutdown()


def test_launch_cancelled_stays_measured(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(dialogs, "ask", lambda *a, **k: False)
    win, c, plat = start(qtbot, tmp_path, fake_obs(), running=False)
    c.on_action("launch_obs")
    qtbot.waitUntil(lambda: "中止しました" in win.log_view.toPlainText(), timeout=5000)
    assert c.state == State.MEASURED and not plat.obs_process.launched
    c.shutdown()


def test_apply_verify_layout_restore(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs)
    connected(qtbot, c)
    c.on_action("apply")
    qtbot.waitUntil(lambda: "適用前の状態" in win.log_view.toPlainText(), timeout=10000)
    assert c.state == State.CONNECTED and not asked["error"]
    assert "apply" in asked["ask"] and "transition" in asked["ask"]           # Studio モード: トランジションも確認
    r = c.record.perspective_rect
    assert obs.get_source_size(obs.source) == (r.w, r.h) and obs.transitions == 1
    assert c.last_snapshot is not None and c.last_snapshot.exists()
    assert "クロップ後" in win.obs_info.text()

    c.on_action("verify")
    qtbot.waitUntil(lambda: win.verdict_label.text() not in ("", "—"), timeout=10000)
    assert "OK" in win.verdict_label.text() and "確認（perspective）: OK" in win.log_view.toPlainText()

    win.anchor_combo.setCurrentIndex(0)                                       # 左寄せ
    assert c.anchor == "top-left"
    c.on_action("layout")
    qtbot.waitUntil(lambda: "配置しました（top-left）" in win.log_view.toPlainText(), timeout=5000)

    c.on_action("restore")
    qtbot.waitUntil(lambda: "戻しました" in win.log_view.toPlainText(), timeout=5000)
    assert "restore" in asked["ask"] and c.state == State.CONNECTED
    c.shutdown()


def test_apply_consistency_error_shows_dialog(qtbot, tmp_path, asked):
    obs = fake_obs(perspective=False)
    obs.raw_size = (3840, 2160)                                               # 計測時（1920×1080）と違う
    win, c, plat = start(qtbot, tmp_path, obs)
    connected(qtbot, c)
    c.on_action("apply")
    qtbot.waitUntil(lambda: bool(asked["error"]), timeout=10000)
    assert asked["error"][0][0] in (3, 4) and c.state == State.CONNECTED
    assert "perspective_filter" in asked["ask"]                               # フィルタがない → 追加の確認
    c.shutdown()


def test_perspective_filter_menu(qtbot, tmp_path, asked):
    obs = fake_obs(perspective=False)
    win, c, plat = start(qtbot, tmp_path, obs)
    connected(qtbot, c)
    c.on_action("perspective_install")
    qtbot.waitUntil(lambda: "フィルタを追加しました" in win.log_view.toPlainText(), timeout=5000)
    assert any(f["name"] == "Perspective" for f in obs.filters)
    c.on_action("perspective_remove")
    qtbot.waitUntil(lambda: "フィルタを削除しました" in win.log_view.toPlainText(), timeout=5000)
    assert not any(f["name"] == "Perspective" for f in obs.filters)
    c.shutdown()


def test_obs_quit_stops_output_preview(qtbot, tmp_path, asked):
    win, c, plat = start(qtbot, tmp_path, fake_obs())
    connected(qtbot, c)
    qtbot.waitUntil(lambda: win.obs_view.image is not None, timeout=5000)
    plat.obs_process.running = False
    qtbot.waitUntil(lambda: c.state == State.MEASURED, timeout=5000)
    assert c.obs_preview is None and win.obs_view.image is None
    c.shutdown()


def test_scene_write(qtbot, tmp_path, asked, monkeypatch):
    scene = tmp_path / "scene.json"
    shutil.copy(FIXTURE, scene)
    before = scene.read_bytes()
    seen = []
    monkeypatch.setattr(dialogs.SceneWriteDialog, "exec",
                        lambda self: seen.append(self.write_btn.isEnabled()) or 1)
    win, c, plat = start(qtbot, tmp_path, fake_obs(), running=False, scene=scene)
    c.on_action("scene_write")
    qtbot.waitUntil(lambda: "シーンファイルを書き込みました" in win.log_view.toPlainText(), timeout=5000)
    assert seen == [True] and "scene_write" in asked["ask"] and scene.read_bytes() != before
    assert list((tmp_path / "state" / "backups").iterdir()) and c.state == State.MEASURED
    c.shutdown()
