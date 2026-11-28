"""段階 3-3: コントローラ（状態遷移・作業スレッド・確認・OBS の接続）。pytest-qt、偽物の OBS。"""

import threading

import pytest

pytest.importorskip("pytestqt")

from fakes import FakeObs, fake_platform, write_config                    # noqa: E402
from obs_autocrop.app.errors import ConsistencyError, ObsTimeout          # noqa: E402
from obs_autocrop.gui import dialogs                                      # noqa: E402
from obs_autocrop.gui.app import main as gui_main                         # noqa: E402
from obs_autocrop.gui.state import State                                  # noqa: E402
from obs_autocrop.gui.workers import TaskRunner                           # noqa: E402

MATRIX = [[0.89, -0.078, 0.059], [0.010, 0.76, 0.017], [0.015, -0.158, 1.0]]


def start(qtbot, tmp_path, *, running=False, obs=None, connect=None):
    plat = fake_platform(tmp_path, running=running)
    win = gui_main(config_path=write_config(tmp_path), platform=plat, state_dir=tmp_path / "state",
                   connect=connect or (lambda c: obs), run=False, poll_ms=50, settle_s=0)
    qtbot.addWidget(win)
    c = win._controller
    return win, c, plat


def test_task_runner_runs_in_worker_thread(qtbot):
    r = TaskRunner()
    try:
        main = threading.get_ident()
        got = []
        r.submit(lambda: threading.get_ident(), got.append)
        qtbot.waitUntil(lambda: bool(got), timeout=3000)
        assert got[0] != main and not r.busy
        errs = []
        r.submit(lambda: 1 / 0, None, errs.append)
        qtbot.waitUntil(lambda: bool(errs), timeout=3000)
        assert isinstance(errs[0], ZeroDivisionError)
    finally:
        r.shutdown()


def test_autoconnect_when_obs_running(qtbot, tmp_path):
    obs = FakeObs(perspective_matrix=MATRIX)
    win, c, _ = start(qtbot, tmp_path, running=True, obs=obs)
    qtbot.waitUntil(lambda: c.state == State.CONNECTED, timeout=3000)
    assert c.session is not None and c.obs_status.order_problems == []
    assert "接続済み" in win.status_labels["obs"].text()
    assert "フィルタの順序 OK" in win.log_view.toPlainText()
    c.shutdown()


def test_obs_quit_and_start_are_followed(qtbot, tmp_path):
    obs = FakeObs(perspective_matrix=MATRIX)
    win, c, plat = start(qtbot, tmp_path, running=True, obs=obs)
    qtbot.waitUntil(lambda: c.state == State.CONNECTED, timeout=3000)
    plat.obs_process.running = False                       # GUI の外で OBS が終了した
    qtbot.waitUntil(lambda: c.state == State.IDLE and c.ws is None, timeout=3000)
    assert "終了中" in win.status_labels["obs"].text() and "OBS が終了しました" in win.log_view.toPlainText()
    plat.obs_process.running = True                        # 起動した → 自動で接続
    qtbot.waitUntil(lambda: c.state == State.CONNECTED, timeout=3000)
    c.shutdown()


def test_connect_failure_returns_to_idle(qtbot, tmp_path):
    def boom(cfg):
        raise ObsTimeout("接続できません（テスト）")
    win, c, plat = start(qtbot, tmp_path, running=True, connect=boom)
    qtbot.waitUntil(lambda: "接続できません" in win.log_view.toPlainText(), timeout=3000)
    assert c.state == State.IDLE and c.ws is None
    c.shutdown()


def test_run_task_error_shows_dialog_and_restores_state(qtbot, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(dialogs, "show_error", lambda parent, code, msg, hint="": shown.append((code, msg)))
    win, c, _ = start(qtbot, tmp_path)
    assert c.state == State.IDLE

    def fail():
        raise ConsistencyError(["フィルタの順序", "device_id"])
    c.run(fail, back=State.IDLE)
    assert c.state == State.WORKING
    qtbot.waitUntil(lambda: bool(shown), timeout=3000)
    assert c.state == State.IDLE and shown[0][0] == 4 and "device_id" in shown[0][1]
    c.shutdown()


def test_confirm_from_worker_thread_uses_ui_dialog(qtbot, tmp_path, monkeypatch):
    threads = []

    def fake_ask(parent, policy, kind, title, message, detail="", ok_text="実行", allow_skip=True):
        threads.append(threading.get_ident())
        return kind != "verify"
    monkeypatch.setattr(dialogs, "ask", fake_ask)
    win, c, _ = start(qtbot, tmp_path)
    results = []
    c.run(lambda: (c.ui.confirm("適用しますか", kind="apply"), c.ui.confirm("確認しますか", kind="verify")),
          done=results.append, back=State.IDLE)
    qtbot.waitUntil(lambda: bool(results), timeout=3000)
    assert results[0] == (True, False)
    assert set(threads) == {threading.get_ident()}          # ダイアログは UI スレッドで出す
    c.shutdown()


def test_confirm_policy_skips_without_dialog(qtbot, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(dialogs.ConfirmDialog, "exec", lambda self: calls.append(1) or 0)
    win, c, _ = start(qtbot, tmp_path)
    c.policy.skip("apply")
    res = []
    c.run(lambda: c.ui.confirm("適用しますか", kind="apply"), done=res.append, back=State.IDLE)
    qtbot.waitUntil(lambda: bool(res), timeout=3000)
    assert res == [True] and calls == [] and "確認を省略" in win.log_view.toPlainText()
    c.shutdown()


def test_wait_for_can_be_cancelled(qtbot, tmp_path):
    win, c, _ = start(qtbot, tmp_path)
    res = []
    c.run(lambda: c.ui.wait_for("OBS を起動してください", lambda: False, timeout=30), done=res.append,
          back=State.IDLE)
    qtbot.wait(200)
    c.ui.cancel.set()
    qtbot.waitUntil(lambda: bool(res), timeout=3000)
    assert res == [False]
    c.shutdown()
