"""GUI のコントローラ（docs/DESIGN_phase3.md 4章・5章）。

状態遷移（gui/state.py）、作業スレッド（TaskRunner）への指示、結果の表示、エラーの表示を担う。
処理は app/ のサービス（ObsSession など）に任せ、OBS への操作はすべて作業スレッドで行う。

段階 3-3: 状態遷移・作業スレッド・確認ダイアログ・OBS の接続（起動中なら自動で接続し、状態を表示）。
計測・適用などのボタンの処理は 3-4 以降。
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import cv2
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMessageBox

from obs_autocrop.app.corners import current_quad
from obs_autocrop.app.errors import ConsistencyError, exit_code
from obs_autocrop.app.session import ObsSession, ObsStatus, connect
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import MeasurementRecord, StateStore, StoreError
from obs_autocrop.gui import dialogs
from obs_autocrop.gui.interaction import GuiInteraction
from obs_autocrop.gui.main_window import ANCHOR_LABELS, MainWindow
from obs_autocrop.gui.preview import GREEN, YELLOW, Overlay
from obs_autocrop.gui.state import State
from obs_autocrop.gui.workers import TaskRunner

CONNECTED_STATES = (State.CONNECTED, State.EDITING_CORNERS)
OBS_POLL_MS = 2000


class Controller:
    def __init__(self, win: MainWindow, cfg: AppConfig, platform, store: StateStore, *,
                 connect_fn: Callable | None = None, settle_s: float = 0.5, poll_ms: int = OBS_POLL_MS):
        """connect_fn(cfg) -> ObsWs はテスト用の差し替え（既定は app.session.connect）。"""
        self.win, self.cfg, self.platform, self.store = win, cfg, platform, store
        self.connect_fn = connect_fn
        self.settle_s = settle_s
        self.state = State.IDLE
        self.record: MeasurementRecord | None = None
        self.ws = None
        self.session: ObsSession | None = None
        self.obs_status: ObsStatus | None = None
        self.connecting = False
        self.last_snapshot: Path | None = None
        self.policy = dialogs.ConfirmPolicy()
        self.ui = GuiInteraction(win, self.policy)
        self.ui.logged.connect(win.log)
        self.ui.stepped.connect(win.set_busy_message)
        self.runner = TaskRunner()
        win.actionTriggered.connect(self.on_action)
        win.closing.connect(self.shutdown)
        win.set_anchor(cfg.layout.anchor)
        self.poll = QTimer()
        self.poll.setInterval(poll_ms)
        self.poll.timeout.connect(self.check_obs)
        self.load()
        self.poll.start()
        self.check_obs()

    @property
    def perspective(self) -> bool:
        return self.cfg.mode == CropMode.PERSPECTIVE

    # ------------------------------------------------------------ 状態

    def set_state(self, state: State) -> None:
        self.state = state
        self.win.set_state(state, perspective=self.perspective, has_measurement=self.record is not None)

    def idle_state(self) -> State:
        return State.MEASURED if self.record is not None else State.IDLE

    def run(self, fn: Callable, *, busy: State = State.WORKING, done: Callable | None = None,
            back: State | None = None, message: str = "") -> None:
        """fn を作業スレッドで実行する。実行中は busy、終わったら done(result)。失敗したらエラーを表示して back に戻る。"""
        back = back if back is not None else self.state
        self.set_state(busy)
        if message:
            self.win.set_busy_message(message)

        def ok(result):
            self.win.set_busy_message("")
            if done:
                done(result)
            elif self.state == busy:
                self.set_state(back)

        def err(exc):
            self.win.set_busy_message("")
            self.set_state(back)
            self.show_error(exc)

        self.runner.submit(fn, ok, err)

    def show_error(self, exc: BaseException) -> None:
        code = int(exit_code(exc))
        if isinstance(exc, ConsistencyError):
            msg = "\n".join(f"・{p}" for p in exc.problems)
        else:
            msg = str(exc) or type(exc).__name__
        hint = ""
        if self.last_snapshot:
            hint = f"OBS に途中まで適用されている場合は「元に戻す」で戻せます（{self.last_snapshot}）。"
        self.win.log(f"エラー: {msg}", "error")
        dialogs.show_error(self.win, code, msg, hint)

    # ------------------------------------------------------------ 読み込み・表示

    def load(self) -> None:
        cfg, w = self.cfg, self.win
        f = cfg.camera.format
        w.set_status(mode="台形補正（perspective）" if self.perspective else "補正なし（bbox）",
                     camera=f"{cfg.camera.identity.describe()}  {f.width}×{f.height} {f.fourcc}",
                     layout=ANCHOR_LABELS.get(cfg.layout.anchor, cfg.layout.anchor), obs="終了中")
        for warn in cfg.warnings:
            w.log(f"config.toml: {warn}", "warn")
        try:
            self.record = self.store.load_measurement()
        except StoreError as e:
            self.record = None
            w.set_status(measurement="なし")
            w.log(str(e))
        if self.record is not None:
            self.show_record(self.record)
        self.set_state(self.idle_state())
        w.log(f"設定: {cfg.path}  状態ファイル: {self.store.root}")

    def show_record(self, rec: MeasurementRecord) -> None:
        w = self.win
        r = rec.perspective_rect
        w.set_status(measurement=f"{rec.timestamp}{'（' + rec.label + '）' if rec.label else ''}"
                     + (f"  R {r.w}×{r.h}" if r else f"  外接矩形 {rec.bbox.w}×{rec.bbox.h}"))
        w.set_crop(rec.crop_for(self.cfg.mode) if (r or not self.perspective) else rec.bbox, rec.frame_size)
        img_path = rec.images.get("frame") or rec.images.get("overlay")
        img = cv2.imread(img_path) if img_path and Path(img_path).exists() else None
        if img is None:
            w.log("計測時の画像がありません（計測し直すと表示されます）", "warn")
            return
        w.measured_view.set_image(img)
        quad = current_quad(rec) if rec.perspective else [
            tuple(rec.markers["corners"][str(rec.markers["positions"][p])])
            for p in ("top-left", "top-right", "bottom-right", "bottom-left")]
        b = rec.bbox
        w.measured_view.set_overlays([Overlay("poly", quad, YELLOW, 2, "外側の四隅"),
                                      Overlay("rect", [(b.x, b.y), (b.x + b.w, b.y + b.h)], GREEN, 2,
                                              "外接矩形（補正なし）")])
        w.measured_view.set_badge(f"計測 {rec.timestamp}")
        if rec.perspective and rec.images.get("frame"):
            w.corner_editor.set_image(img)
            w.corner_editor.set_corners(quad)
            w.corner_editor.rect_r = ((r.x, r.y), (r.x + r.w, r.y + r.h))

    def show_obs_status(self, st: ObsStatus) -> None:
        self.obs_status = st
        self.win.set_status(obs=f"接続済み（OBS {st.obs_version}"
                            + ("、Studio モード" if st.studio_mode else "")
                            + ("、録画中" if st.recording else "") + ("、配信中" if st.streaming else "") + "）")
        order = "OK" if not st.order_problems else "NG（" + "; ".join(st.order_problems) + "）"
        p = st.perspective
        persp = ("なし" if p is None else
                 f"{'有効' if p.enabled else '無効'}・シェーダー {p.version}・"
                 f"{'単位行列' if st.perspective_identity else '補正中'}")
        self.win.log(f"OBS: ソース {st.source!r} {st.source_size[0]}×{st.source_size[1]}  フィルタの順序 {order}"
                     f"  射影補正 {persp}  クロップ {st.crop}", "ok" if not st.order_problems else "warn")
        for n in st.notes:
            self.win.log(n, "warn")

    # ------------------------------------------------------------ OBS の接続

    def _connect(self):
        ws = self.connect_fn(self.cfg) if self.connect_fn else connect(self.cfg, self.platform, wait=True)
        session = ObsSession(self.cfg, ws, source_adapter=self.platform.source_adapter, settle_s=self.settle_s)
        return ws, session, session.status()

    def connect_obs(self) -> None:
        if self.connecting or self.ws is not None:
            return
        self.connecting = True
        self.win.log("OBS に接続しています…")

        def done(result):
            self.connecting = False
            self.ws, self.session, st = result
            self.set_state(State.CONNECTED)
            self.show_obs_status(st)

        def fail(exc):
            self.connecting = False
            self.win.set_status(obs="起動中（接続できません）")
            self.win.log(f"OBS に接続できません: {exc}", "warn")
            self.set_state(self.idle_state())

        self.set_state(State.LAUNCHING)
        self.runner.submit(self._connect, done, fail)

    def disconnect_obs(self, reason: str = "") -> None:
        ws = self.ws
        self.ws = self.session = self.obs_status = None
        if ws is not None:
            self.runner.submit(lambda: ws.disconnect())
        if reason:
            self.win.log(reason, "warn")

    def check_obs(self) -> None:
        """OBS の起動・終了を見張る（GUI の外で起動・終了された場合も追う）。"""
        if self.runner.busy and not self.connecting:
            return
        running = self.platform.obs_process.is_running()
        if running and self.ws is None and self.state in (State.IDLE, State.MEASURED) and not self.connecting:
            self.win.set_status(obs="起動中")
            self.connect_obs()
        elif not running and (self.ws is not None or self.state in CONNECTED_STATES):
            self.disconnect_obs("OBS が終了しました")
            self.win.set_status(obs="終了中")
            self.set_state(self.idle_state())
        elif not running and self.state in (State.IDLE, State.MEASURED):
            self.win.set_status(obs="終了中")

    def shutdown(self) -> None:
        self.poll.stop()
        self.ui.cancel.set()
        self.disconnect_obs()
        self.runner.shutdown()

    # ------------------------------------------------------------ 操作

    def on_action(self, name: str) -> None:
        if name == "open_state_dir":
            QMessageBox.information(self.win, "状態ファイルの場所",
                                    f"{self.store.root}\n（最新の計測結果、履歴、スナップショット、画像、ログ）")
        elif name == "help":
            QMessageBox.information(self.win, "使い方", "docs/manual-test.md を参照してください。")
        else:
            self.win.log(f"「{name}」は段階 3-4 以降で組み込みます", "warn")
