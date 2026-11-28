"""段階 3-1: 画面のモック（pytest-qt、画面なし）。"""

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pytestqt")

from PyQt6.QtCore import QPointF, Qt                                   # noqa: E402
from PyQt6.QtWidgets import QDialog                                    # noqa: E402

from obs_autocrop.gui import dialogs                                   # noqa: E402
from obs_autocrop.gui.main_window import MainWindow                    # noqa: E402
from obs_autocrop.gui.mock import MockController, synthetic_frame      # noqa: E402
from obs_autocrop.gui.state import ACTIONS, State, enabled_actions     # noqa: E402
from obs_autocrop.models import CropRect                               # noqa: E402


# ---------------------------------------------------------------- 状態ごとに押せる操作（Qt なし）

def test_enabled_actions_table():
    assert enabled_actions(State.IDLE, perspective=True, has_measurement=False) == {
        "preview", "measure", "launch_obs", "markers"}
    con = enabled_actions(State.CONNECTED, perspective=True, has_measurement=True)
    assert {"apply", "verify", "crop", "corner_edit", "perspective_filter"} <= con and "measure" not in con
    assert "corner_edit" not in enabled_actions(State.CONNECTED, perspective=False, has_measurement=True)
    assert "apply" not in enabled_actions(State.CONNECTED, perspective=True, has_measurement=False)
    for s in (State.MEASURING, State.LAUNCHING, State.WORKING):
        assert enabled_actions(s, perspective=True, has_measurement=True) == set()
    for s in State:
        assert enabled_actions(s, perspective=True, has_measurement=True) <= set(ACTIONS)


def test_confirm_policy():
    p = dialogs.ConfirmPolicy()
    assert p.should_ask("apply")
    p.skip("apply")
    assert not p.should_ask("apply") and p.should_ask("verify")
    p.reset()
    assert p.should_ask("apply")


# ---------------------------------------------------------------- ウィンドウ

@pytest.fixture
def win(qtbot):
    w = MainWindow("test")
    qtbot.addWidget(w)
    return w


def test_buttons_follow_state(win):
    win.set_state(State.IDLE, perspective=True, has_measurement=False)
    assert win.buttons["measure"].isEnabled() and not win.buttons["apply"].isEnabled()
    assert not win.crop_spins["x"].isEnabled()
    win.set_state(State.CONNECTED, perspective=True, has_measurement=True)
    assert win.buttons["apply"].isEnabled() and not win.buttons["measure"].isEnabled()
    assert win.crop_spins["w"].isEnabled() and win.perspective_menu.isEnabled()
    win.set_state(State.PREVIEWING, perspective=True, has_measurement=False)
    assert win.preview_btn.text() == "プレビュー停止" and win.preview_btn.isChecked()


def test_crop_spin_emits_only_on_user_change(win, qtbot):
    win.set_state(State.CONNECTED, perspective=True, has_measurement=True)
    seen = []
    win.cropEdited.connect(seen.append)
    win.set_crop(CropRect(10, 20, 300, 200), (1920, 1080))     # プログラムから: 出さない
    assert seen == [] and win.crop() == CropRect(10, 20, 300, 200)
    win.crop_spins["w"].stepBy(1)                               # ユーザーの操作
    assert seen[-1] == CropRect(10, 20, 301, 201)               # 縦横比の固定（既定）で h も合わせる


def test_crop_aspect_lock(win):
    win.set_state(State.CONNECTED, perspective=True, has_measurement=True)
    assert win.aspect_box.isChecked()                             # 既定は固定
    win.set_crop(CropRect(753, 64, 2142, 1529), (3840, 2160))     # 計測値の比 2142/1529
    seen = []
    win.cropEdited.connect(seen.append)
    win.crop_spins["w"].setValue(2000)
    assert win.crop() == CropRect(753, 64, 2000, round(2000 * 1529 / 2142))
    win.crop_spins["h"].setValue(1000)
    assert win.crop().w == round(1000 * 2142 / 1529) and len(seen) == 2
    win.crop_spins["x"].setValue(800)                              # x・y はそのまま
    assert win.crop().h == 1000
    win.crop_spins["w"].setValue(3840)                             # h が 2160 を超える → 比に合わせて w を戻す
    assert win.crop().h == 2160 and win.crop().w == round(2160 * 2142 / 1529)
    win.aspect_box.setChecked(False)                               # 固定しない
    h = win.crop().h
    win.crop_spins["w"].setValue(1500)
    assert win.crop().h == h
    win.aspect_box.setChecked(True)                                # 固定し直す: その時点の比を保つ
    win.crop_spins["h"].setValue(h // 2)
    assert win.crop().w == round((h // 2) * 1500 / h)


def test_action_signals(win, qtbot):
    win.set_state(State.CONNECTED, perspective=True, has_measurement=True)
    with qtbot.waitSignal(win.actionTriggered) as blocker:
        qtbot.mouseClick(win.buttons["apply"], Qt.MouseButton.LeftButton)
    assert blocker.args == ["apply"]
    with qtbot.waitSignal(win.actionTriggered) as blocker:
        win.menu_actions["markers"].trigger()
    assert blocker.args == ["markers"]


def test_corner_editor_drag_and_keys(win, qtbot):
    img, quad = synthetic_frame(640, 360)
    ed = win.corner_editor
    ed.resize(640, 360)
    ed.set_image(img)
    ed.set_corners([(x / 3, y / 3) for x, y in quad])
    win.set_state(State.EDITING_CORNERS, perspective=True, has_measurement=True)
    seen = []
    ed.cornersChanged.connect(seen.append)
    start = ed.to_widget(*ed.corners[0])
    qtbot.mousePress(ed, Qt.MouseButton.LeftButton, pos=start.toPoint())
    qtbot.mouseMove(ed, pos=(start + QPointF(20, 10)).toPoint())
    qtbot.mouseRelease(ed, Qt.MouseButton.LeftButton, pos=(start + QPointF(20, 10)).toPoint())
    assert seen and ed.active == 0
    x0, y0 = ed.corners[0]
    qtbot.keyClick(ed, Qt.Key.Key_Right)
    qtbot.keyClick(ed, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert ed.corners[0] == (x0 + 1, y0 + 10)
    win.set_state(State.CONNECTED, perspective=True, has_measurement=True)   # 編集中以外は動かせない
    n = len(seen)
    qtbot.keyClick(ed, Qt.Key.Key_Right)
    assert len(seen) == n


def test_ask_dialog_skip(win, monkeypatch):
    policy = dialogs.ConfirmPolicy()
    answers = iter([(QDialog.DialogCode.Accepted, True)])

    def fake_exec(self):
        code, skip = next(answers)
        self.skip_box.setChecked(skip)
        return code
    monkeypatch.setattr(dialogs.ConfirmDialog, "exec", fake_exec)
    assert dialogs.ask(win, policy, "apply", "t", "m") is True
    assert dialogs.ask(win, policy, "apply", "t", "m") is True       # 省略（ダイアログを出さない）
    assert not policy.should_ask("apply")


# ---------------------------------------------------------------- モック

def test_mock_flow(win, qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(dialogs.ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    c = MockController(win, tmp_path)           # 状態ディレクトリが空 → 合成画像
    assert c.data.source == "合成画像" and c.state == State.IDLE
    win.actionTriggered.emit("preview")
    assert c.state == State.PREVIEWING and c.live.isActive()
    win.actionTriggered.emit("measure")
    assert c.state == State.MEASURING
    qtbot.waitUntil(lambda: c.state == State.MEASURED, timeout=4000)
    assert c.has_measurement and win.crop() == c.data.rect
    win.actionTriggered.emit("launch_obs")
    qtbot.waitUntil(lambda: c.state == State.CONNECTED, timeout=4000)
    win.actionTriggered.emit("verify")
    qtbot.waitUntil(lambda: c.state == State.CONNECTED and win.verdict_label.text().startswith("OK"), timeout=4000)
    win.corner_box.setChecked(True)
    assert c.state == State.EDITING_CORNERS
    win.corner_box.setChecked(False)
    assert c.state == State.CONNECTED


# ---------------------------------------------------------------- 段階 3-2: 本物の設定での起動（読み取りのみ）

def test_gui_real_start_shows_last_measurement(qtbot, tmp_path):
    from fakes import fake_platform, synthetic_frame as synth, write_config
    from obs_autocrop.app.interaction import AutoInteraction
    from obs_autocrop.app.measure import Measurer
    from obs_autocrop.app.settings import AppConfig
    from obs_autocrop.app.store import StateStore
    from obs_autocrop.gui.app import main as gui_main

    cfgp = write_config(tmp_path)
    plat = fake_platform(tmp_path, frame=synth())
    rec = Measurer(AppConfig.load(cfgp), plat, StateStore(tmp_path / "state"), AutoInteraction()).measure().record
    win = gui_main(config_path=cfgp, platform=plat, state_dir=tmp_path / "state", run=False)
    qtbot.addWidget(win)
    c = win._controller
    assert c.record == rec and c.state == State.MEASURED              # 計測結果があれば「計測済み」から
    assert win.crop() == rec.perspective_rect                         # 台形補正（config）なので R
    assert win.measured_view.image is not None and win.corner_editor.image is not None
    assert len(win.corner_editor.corners) == 4
    assert "R " in win.status_labels["measurement"].text()
    win.actionTriggered.emit("measure")                               # 3-4 以降: ログに案内だけ
    assert "3-4" in win.log_view.toPlainText()
    c.shutdown()


def test_gui_real_start_without_measurement(qtbot, tmp_path):
    from fakes import fake_platform, write_config
    from obs_autocrop.gui.app import main as gui_main
    win = gui_main(config_path=write_config(tmp_path), platform=fake_platform(tmp_path),
                   state_dir=tmp_path / "state", run=False)
    qtbot.addWidget(win)
    assert win._controller.record is None and win.status_labels["measurement"].text() == "なし"
    assert not win.buttons["apply"].isEnabled()
    win._controller.shutdown()
