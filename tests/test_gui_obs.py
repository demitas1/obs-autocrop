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
    def ask_apply(parent, info, allow_skip=True):
        log["ask"].append("apply")
        log["apply_info"] = info
        return dialogs.ApplyChoice(log.get("anchor", info.anchor), True), False

    monkeypatch.setattr(dialogs, "ask", ask)
    monkeypatch.setattr(dialogs, "ask_apply", ask_apply)
    monkeypatch.setattr(dialogs, "ask_transition", lambda parent, what: log["ask"].append("transition") or True)
    monkeypatch.setattr(dialogs, "ask_close", lambda parent: log["ask"].append("close") or log.get("close", "keep"))
    monkeypatch.setattr(dialogs, "inform", lambda parent, title, text: log["inform"].append(text))
    monkeypatch.setattr(dialogs, "ask_corner_leave",
                        lambda parent: log["ask"].append("corner_leave") or log.get("corner_leave", "keep"))
    monkeypatch.setattr(dialogs, "show_error",
                        lambda p, code, msg, hint="": log["error"].append((code, msg, hint)))
    log["inform"] = []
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
    assert asked["ask"] == ["apply"]                                          # 質問は適用のダイアログだけ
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

    c.on_action("restore")                                                    # 直前の操作（配置）を取り消す
    qtbot.waitUntil(lambda: "取り消しました（配置）" in win.log_view.toPlainText(), timeout=5000)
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
    assert asked["apply_info"].filter_action == "install"                     # フィルタがない → ダイアログで明示
    assert any(f["name"] == "Perspective" for f in obs.filters)               # 適用の中で追加した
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


# ---------------------------------------------------------------- 段階 3-5b

def crop_of(obs):
    return dict(next(f for f in obs.filters if f["name"] == "Crop/Pad")["settings"])


def test_undo_steps_back_and_revert_to_start(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs)
    connected(qtbot, c)
    original = crop_of(obs)
    assert not win.undo_actions["restore"].isEnabled() and not win.undo_actions["restore_start"].isEnabled()
    c.on_action("apply")
    qtbot.waitUntil(lambda: c.applied and c.state == State.CONNECTED, timeout=10000)
    c.on_action("layout")
    qtbot.waitUntil(lambda: len(c.undo_stack) == 2 and c.state == State.CONNECTED, timeout=5000)
    assert [k for k, _ in c.undo_stack] == ["apply", "layout"] and c.start_snapshot is not None
    assert win.undo_actions["restore"].isEnabled() and win.undo_actions["restore_start"].isEnabled()
    transitions = obs.transitions
    c.on_action("restore")                                                     # 配置を取り消す
    qtbot.waitUntil(lambda: len(c.undo_stack) == 1 and c.state == State.CONNECTED, timeout=5000)
    assert c.applied and obs.transitions == transitions + 1                    # Studio モード: 取り消しもトランジション
    c.on_action("restore")                                                     # 適用を取り消す
    qtbot.waitUntil(lambda: not c.undo_stack and c.state == State.CONNECTED, timeout=5000)
    assert not c.applied and crop_of(obs) == original
    assert not win.undo_actions["restore"].isEnabled() and win.undo_actions["restore_start"].isEnabled()
    c.on_action("apply")
    qtbot.waitUntil(lambda: c.applied and c.state == State.CONNECTED, timeout=10000)
    c.on_action("restore_start")
    qtbot.waitUntil(lambda: "開始時の状態に戻しました" in win.log_view.toPlainText(), timeout=5000)
    assert not c.changed and not c.undo_stack and crop_of(obs) == original
    c.shutdown()


def test_apply_failure_rolls_back(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs)
    connected(qtbot, c)
    original = crop_of(obs)
    pf = next(f for f in obs.filters if f["name"] == "Perspective")
    matrix_before = {k: v for k, v in pf["settings"].items() if k.startswith("m")}

    def broken(source, name, rect):
        raise RuntimeError("クロップの設定に失敗（テスト）")
    obs.set_crop = broken                                                      # 行列を設定した後で失敗する
    c.on_action("apply")
    qtbot.waitUntil(lambda: bool(asked["error"]), timeout=10000)
    code, msg, hint = asked["error"][0]
    assert "失敗（テスト）" in msg and "自動で戻しました" in hint
    assert crop_of(obs) == original and not c.applied and not c.undo_stack
    assert {k: v for k, v in pf["settings"].items() if k.startswith("m")} == matrix_before
    c.shutdown()


def test_apply_dialog_skip_reuses_choice(qtbot, tmp_path, asked):
    asked["anchor"] = "top-right"
    win, c, plat = start(qtbot, tmp_path, fake_obs())
    connected(qtbot, c)
    c.policy.skip("apply")                                                     # 省略は前回の選択があるときだけ効く
    c.on_action("apply")
    qtbot.waitUntil(lambda: c.applied and c.state == State.CONNECTED, timeout=10000)
    assert asked["ask"] == ["apply"] and c.anchor == "top-right" and win.anchor_combo.currentData() == "top-right"
    c.on_action("apply")
    qtbot.waitUntil(lambda: len(c.undo_stack) == 2 and c.state == State.CONNECTED, timeout=10000)
    assert asked["ask"] == ["apply"] and "（確認を省略）適用" in win.log_view.toPlainText()
    c.shutdown()


def test_streaming_asks_transition(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs)
    connected(qtbot, c)
    obs.streaming = True
    c.on_action("apply")                                                       # ダイアログの情報に配信中が出る
    qtbot.waitUntil(lambda: c.applied and c.state == State.CONNECTED, timeout=10000)
    c.on_action("layout")                                                      # 状態を取り直したので配信中
    qtbot.waitUntil(lambda: "配置しました" in win.log_view.toPlainText(), timeout=5000)
    assert "transition" in asked["ask"]
    c.shutdown()


def test_close_asks_when_changed_and_reverts(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs)
    connected(qtbot, c)
    original = crop_of(obs)
    assert win.close()                                                         # まだ OBS を変えていない: そのまま閉じる
    (tmp_path / "b").mkdir()
    win2, c2, _ = start(qtbot, tmp_path / "b", obs)
    connected(qtbot, c2)
    c2.on_action("apply")
    qtbot.waitUntil(lambda: c2.applied and c2.state == State.CONNECTED, timeout=10000)
    asked["close"] = "cancel"
    assert not win2.close() and win2.isVisible()
    asked["close"] = "revert"
    assert not win2.close()                                                    # 戻してから閉じる
    qtbot.waitUntil(lambda: not win2.isVisible(), timeout=5000)
    assert crop_of(obs) == original
    c2.shutdown()


def test_close_while_busy_waits(qtbot, tmp_path, asked):
    import threading
    gate = threading.Event()
    win, c, plat = start(qtbot, tmp_path, fake_obs(), running=False)
    c.run(lambda: gate.wait(5))
    assert not win.close() and asked["inform"]                                 # 作業中は閉じない
    gate.set()
    qtbot.waitUntil(lambda: not c.runner.busy, timeout=5000)
    assert win.close()
    c.shutdown()


# ---------------------------------------------------------------- 段階 3-6: 映す範囲の微調整

def applied(qtbot, c):
    c.on_action("apply")
    qtbot.waitUntil(lambda: c.applied and c.state == State.CONNECTED, timeout=10000)


def test_crop_spins_adjust_obs_and_undo_as_one_step(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs)
    c._settle_timer.setInterval(100)
    connected(qtbot, c)
    applied(qtbot, c)
    r = c.record.perspective_rect
    assert win.crop() == r                                                     # スピンボックスは OBS の値
    transitions = obs.transitions
    win.aspect_box.setChecked(False)
    win.crop_spins["x"].setValue(r.x + 2)
    win.crop_spins["x"].setValue(r.x + 4)
    win.crop_spins["w"].setValue(r.w - 10)
    qtbot.waitUntil(lambda: "映す範囲: " in win.log_view.toPlainText(), timeout=5000)
    qtbot.waitUntil(lambda: not c.runner.busy, timeout=5000)
    want = (r.x + 4, r.y, r.w - 10, r.h)
    assert obs.get_source_size(obs.source) == (r.w - 10, r.h)
    s = crop_of(obs)
    assert (s["left"], s["top"], s["cx"], s["cy"]) == want
    assert [k for k, _ in c.undo_stack] == ["apply", "adjust"]                 # 続けた変更は 1 つの取り消し
    assert obs.transitions == transitions + 1                                  # 落ち着いたら 1 回だけトランジション
    assert c.adjusted and c.crop_dirty and {k: v for k, _, v in win.step_items}["adjust"] == "done"
    assert c.apply_info(c.record).unsaved_adjust
    c.on_action("restore")                                                     # 微調整を取り消す → 適用直後の R
    qtbot.waitUntil(lambda: [k for k, _ in c.undo_stack] == ["apply"] and c.state == State.CONNECTED, timeout=5000)
    assert obs.get_source_size(obs.source) == (r.w, r.h) and win.crop() == r and not c.crop_dirty
    c.shutdown()


def test_crop_reset_and_save(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs)
    c._settle_timer.setInterval(50)
    connected(qtbot, c)
    applied(qtbot, c)
    r = c.record.perspective_rect
    win.aspect_box.setChecked(False)
    win.crop_spins["y"].setValue(r.y + 6)
    qtbot.waitUntil(lambda: "映す範囲: " in win.log_view.toPlainText(), timeout=5000)
    c.on_action("crop_save")
    qtbot.waitUntil(lambda: "保存しました" in win.log_view.toPlainText(), timeout=5000)
    saved = c.store.load_measurement()
    assert saved.perspective_rect.y == r.y + 6 and saved.measured_rect == r and not c.crop_dirty
    assert c.record == saved and c.state == State.CONNECTED and "adjusted" in saved.label
    c.on_action("crop_reset")                                                  # 計測した R に戻す
    qtbot.waitUntil(lambda: crop_of(obs)["top"] == r.y and not c.runner.busy, timeout=5000)
    assert win.crop() == r and c.crop_dirty
    c.shutdown()


def test_crop_clamped_to_frame(qtbot, tmp_path, asked):
    obs = fake_obs()
    win, c, plat = start(qtbot, tmp_path, obs)
    connected(qtbot, c)
    applied(qtbot, c)
    from obs_autocrop.models import CropRect
    c.on_crop_edited(CropRect(1900, 0, 500, 500))                              # 1920×1080 からはみ出す
    qtbot.waitUntil(lambda: "clamped" in win.log_view.toPlainText(), timeout=5000)
    qtbot.waitUntil(lambda: not c.runner.busy, timeout=5000)
    assert win.crop().x + win.crop().w <= 1920
    c.shutdown()


# ---------------------------------------------------------------- 段階 3-7: 台形補正の手動調整

def obs_matrix(obs):
    import numpy as np
    from obs_autocrop.vision.homography import MATRIX_KEYS
    st = next(f for f in obs.filters if f["name"] == "Perspective")["settings"]
    return np.array([st[k] for k in MATRIX_KEYS], float).reshape(3, 3)


def editing(qtbot, tmp_path, obs):
    win, c, plat = start(qtbot, tmp_path, obs)
    c._settle_timer.setInterval(50)
    c._corner_settle.setInterval(50)
    connected(qtbot, c)
    applied(qtbot, c)
    win.corner_box.setChecked(True)
    assert c.state == State.EDITING_CORNERS and win.tabs.currentIndex() == 3
    return win, c, plat


def moved(c, dx=6.0, dy=4.0):
    from obs_autocrop.app.corners import current_quad
    q = [list(p) for p in current_quad(c.record)]
    q[1] = [q[1][0] + dx, q[1][1] + dy]                                       # 右上を動かす
    return [tuple(p) for p in q]


def test_corner_edit_sends_matrix_and_verifies_with_edited_corners(qtbot, tmp_path, asked):
    import numpy as np
    from obs_autocrop.app.corners import is_edited
    obs = fake_obs()
    win, c, plat = editing(qtbot, tmp_path, obs)
    before = obs_matrix(obs).copy()
    transitions = obs.transitions
    c.on_corners_edited(moved(c, 3, 2))
    c.on_corners_edited(moved(c, 6, 4))                                       # 続けた変更
    qtbot.waitUntil(lambda: "（保存していません）" in win.log_view.toPlainText() and not c.runner.busy, timeout=5000)
    rec = c.editing_rec
    assert is_edited(rec) and c.corners_dirty and c.working_record is rec
    assert np.allclose(obs_matrix(obs), np.array(rec.perspective_matrix), atol=1e-6)
    assert not np.allclose(obs_matrix(obs), before)
    r = rec.perspective_rect
    assert obs.get_source_size(obs.source) == (r.w, r.h) and win.crop() == r
    assert [k for k, _ in c.undo_stack] == ["apply", "corners"] and obs.transitions == transitions + 1
    c.on_action("verify")                                                     # 動かした四隅で確認（決定 2）
    qtbot.waitUntil(lambda: win.verdict_label.text() not in ("", "—"), timeout=10000)
    assert c.verdict in ("OK", "OK_SCALED") and c.state == State.EDITING_CORNERS
    assert "手動調整しています" in win.log_view.toPlainText()
    c.shutdown()


def test_corner_save_and_leave(qtbot, tmp_path, asked):
    from obs_autocrop.app.corners import is_edited
    obs = fake_obs()
    win, c, plat = editing(qtbot, tmp_path, obs)
    c.on_corners_edited(moved(c))
    qtbot.waitUntil(lambda: c.corners_dirty and not c.runner.busy, timeout=5000)
    asked["corner_leave"] = "cancel"
    win.corner_box.setChecked(False)                                          # 保存していない → 確認 → 続ける
    assert c.state == State.EDITING_CORNERS and win.corner_box.isChecked()
    asked["corner_leave"] = "save"
    win.corner_box.setChecked(False)                                          # 保存して終える
    qtbot.waitUntil(lambda: c.state == State.CONNECTED and not c.corners_dirty, timeout=5000)
    saved = c.store.load_measurement()
    assert is_edited(saved) and saved == c.record and "+corners" in saved.label
    assert not win.corner_box.isChecked()
    c.shutdown()


def test_corner_undo_and_reset(qtbot, tmp_path, asked):
    import numpy as np
    from obs_autocrop.app.corners import is_edited
    obs = fake_obs()
    win, c, plat = editing(qtbot, tmp_path, obs)
    applied_matrix = obs_matrix(obs).copy()
    c.on_corners_edited(moved(c))
    qtbot.waitUntil(lambda: c.corners_dirty and not c.runner.busy and not c._corner_open, timeout=5000)
    c.on_action("corner_reset")                                               # 計測した四隅に戻す（これも 1 つの操作）
    qtbot.waitUntil(lambda: not c.corners_dirty and not c.runner.busy and not c._corner_open, timeout=5000)
    assert not is_edited(c.editing_rec) and np.allclose(obs_matrix(obs), applied_matrix, atol=1e-9)
    assert [k for k, _ in c.undo_stack] == ["apply", "corners", "corners"]
    win.corner_box.setChecked(False)
    assert c.state == State.CONNECTED
    c.on_action("restore")                                                    # 「戻す」を取り消す → 動かした四隅
    qtbot.waitUntil(lambda: len(c.undo_stack) == 2 and c.state == State.CONNECTED, timeout=5000)
    assert c.corners_dirty and is_edited(c.editing_rec)
    c.on_action("restore")                                                    # 手動調整を取り消す → 適用直後
    qtbot.waitUntil(lambda: len(c.undo_stack) == 1 and c.state == State.CONNECTED, timeout=5000)
    assert not c.corners_dirty and c.working_record is c.record
    assert np.allclose(obs_matrix(obs), applied_matrix, atol=1e-9)
    c.shutdown()


def test_invalid_corners_do_not_touch_obs(qtbot, tmp_path, asked):
    import numpy as np
    obs = fake_obs()
    win, c, plat = editing(qtbot, tmp_path, obs)
    m = obs_matrix(obs).copy()
    q = moved(c, 0, 0)
    q[0], q[2] = q[2], q[0]                                                   # 凸でない四角形
    c.on_corners_edited(q)
    qtbot.waitUntil(lambda: "この四隅では補正できません" in win.log_view.toPlainText(), timeout=5000)
    assert np.allclose(obs_matrix(obs), m) and [k for k, _ in c.undo_stack] == ["apply"] and not c.corners_dirty
    c.shutdown()


# ---------------------------------------------------------------- 表示の向き（OBS のシーンアイテムの反転）

def test_views_follow_obs_item_flip(qtbot, tmp_path, asked):
    scene = tmp_path / "scene.json"
    shutil.copy(FIXTURE, scene)
    win, c, plat = start(qtbot, tmp_path, fake_obs(), running=False, scene=scene)
    views = (win.camera_view, win.measured_view, win.obs_view, win.corner_editor)
    assert c.flip == (True, True) and all(v.flip == (True, True) for v in views)   # OBS の終了中: シーンファイルから
    assert "180° 回転" in win.log_view.toPlainText()
    obs = fake_obs()
    obs.transform = {**obs.transform, "scaleX": 1.3, "scaleY": 1.3}          # OBS 側で反転をやめた
    (tmp_path / "b").mkdir()
    win2, c2, _ = start(qtbot, tmp_path / "b", obs, scene=scene)
    connected(qtbot, c2)
    assert c2.flip == (False, False) and win2.obs_view.flip == (False, False)   # 接続中: OBS の値
    c.shutdown()
    c2.shutdown()
