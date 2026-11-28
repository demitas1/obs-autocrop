"""GUI のコントローラ（docs/DESIGN_phase3.md 4章・5章）。

状態遷移（gui/state.py）、作業スレッド（TaskRunner）への指示、結果の表示、エラーの表示を担う。
処理は app/ のサービス（ObsSession など）に任せ、OBS への操作はすべて作業スレッドで行う。

段階 3-3: 状態遷移・作業スレッド・確認ダイアログ・OBS の接続（起動中なら自動で接続し、状態を表示）。
段階 3-4: カメラのライブプレビュー（マーカーの重ね書き）→ 計測 → 計測結果の表示、マーカーの生成。
段階 3-5: OBS の起動・接続、適用・確認・配置・元に戻す、射影補正のフィルタ、シーンファイルの書き込み、
OBS の出力のプレビュー（別の websocket 接続、グリッド）。
段階 3-5b（docs/UI_FLOW_phase3.md 6・7章）: 作業の開始時のスナップショットと取り消し（直前・開始時）、閉じるときの確認、
適用の質問をまとめたダイアログ（Studio モードでは常にトランジション、失敗したら自動で戻す）、段階の表示。
段階 3-6: 映す範囲の微調整（スピンボックス → 100ms のデバウンス → クロップと配置。続けた変更は 1 つの取り消しにまとめ、
変更が落ち着いたらトランジション）、計測値に戻す、保存。
段階 3-7: 台形補正の手動調整（四隅のドラッグ → 100ms のデバウンス → R と行列を計算し直して OBS へ。続けた変更は 1 つの
取り消し。確認は動かした四隅で行う）、計測した四隅に戻す、保存。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QInputDialog, QMessageBox

from obs_autocrop.app import corners as acorners
from obs_autocrop.app import markers as amk
from obs_autocrop.app.apply import Applier, ApplyResult
from obs_autocrop.app.corners import current_quad
from obs_autocrop.app.errors import Cancelled, ConsistencyError, exit_code
from obs_autocrop.app.live import LiveInfo, LivePreview
from obs_autocrop.app.measure import Measurer, MeasureResult
from obs_autocrop.app.run import RunFlow
from obs_autocrop.app.session import ObsSession, ObsStatus, connect
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import MeasurementRecord, StateStore, StoreError
from obs_autocrop.app.verify import Verifier, VerifyResult
from obs_autocrop.cli import render
from obs_autocrop.gui import dialogs
from obs_autocrop.gui.interaction import GuiInteraction
from obs_autocrop.gui.main_window import ANCHOR_LABELS, MainWindow
from obs_autocrop.gui.preview import CYAN, GREEN, RED, YELLOW, Overlay
from obs_autocrop.gui.state import State, steps
from obs_autocrop.gui.workers import CameraPreviewWorker, ObsPreviewWorker, TaskRunner
from obs_autocrop.models import CropRect
from obs_autocrop.obsctl.scene_file import SceneCollection

CONNECTED_STATES = (State.CONNECTED, State.EDITING_CORNERS)
OBS_POLL_MS = 2000
CROP_DEBOUNCE_MS = 100       # スピンボックスの変更を OBS に送るまで待つ時間
ADJUST_SETTLE_MS = 800       # 最後の変更からこの時間たったら微調整の区切り（トランジション・ログ）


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
        self.camera: CameraPreviewWorker | None = None
        self._after_camera: Callable | None = None
        self._camera_error: BaseException | None = None
        self._frame_times: list[float] = []
        self.live_fps = 5.0
        self._frame_img = None
        self.obs_preview: ObsPreviewWorker | None = None
        self._obs_times: list[float] = []
        self.obs_preview_fps = 3.0
        self.anchor = cfg.layout.anchor
        win.anchorChanged.connect(self.on_anchor_changed)
        self.flip = (False, False)                          # 表示の反転（OBS のシーンアイテムに合わせる）
        # 作業（GUI の起動から閉じるまで）の記録: 取り消しと段階の表示に使う
        self.start_snapshot: Path | None = None             # 最初に OBS を変える直前の状態
        self.undo_stack: list[tuple[str, Path]] = []        # (操作の種類, その操作の直前のスナップショット)
        self.changed = False                                # 開始時から OBS を変えたか
        self.applied = False                                # この作業で適用したか
        self.verdict = ""                                   # 最後の確認の判定
        self.apply_choice: dialogs.ApplyChoice | None = None
        self._closing_ok = False
        win.close_guard = self.can_close
        # 映す範囲の微調整（3-6）
        self.adjusted = False                               # この作業で微調整した
        self.crop_dirty = False                             # 微調整を保存していない
        self._pending_crop: CropRect | None = None
        self._crop_inflight = False
        self._adjust_open = False                           # 続けて変更している間（1 つの取り消しにまとめる）
        self._adjust_push = False
        self._adjust_transition = False
        self._crop_timer = QTimer()
        self._crop_timer.setSingleShot(True)
        self._crop_timer.setInterval(CROP_DEBOUNCE_MS)
        self._crop_timer.timeout.connect(self._flush_crop)
        self._settle_timer = QTimer()
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(ADJUST_SETTLE_MS)
        self._settle_timer.timeout.connect(self._finish_adjust)
        win.cropEdited.connect(self.on_crop_edited)
        # 台形補正の手動調整（3-7）
        self.editing_rec: MeasurementRecord | None = None   # 四隅を動かした計測結果（保存するまで）
        self.corners_dirty = False
        self._corner_recs: dict[Path, MeasurementRecord | None] = {}   # 取り消しの一覧 → その直前の editing_rec
        self._pending_quad: list | None = None
        self._quad_inflight = False
        self._corner_open = False
        self._corner_push = False
        self._corner_transition = False
        self._quad_timer = QTimer()
        self._quad_timer.setSingleShot(True)
        self._quad_timer.setInterval(CROP_DEBOUNCE_MS)
        self._quad_timer.timeout.connect(self._flush_quad)
        self._corner_settle = QTimer()
        self._corner_settle.setSingleShot(True)
        self._corner_settle.setInterval(ADJUST_SETTLE_MS)
        self._corner_settle.timeout.connect(self._finish_corners)
        win.cornersEdited.connect(self.on_corners_edited)
        win.cornerEditToggled.connect(self.on_corner_toggle)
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
        if self.state == State.EDITING_CORNERS and state not in (State.EDITING_CORNERS, State.WORKING):
            self._end_corner_editing()
        self.state = state
        self.win.set_state(state, perspective=self.perspective, has_measurement=self.record is not None)
        box = self.win.corner_box
        want = state == State.EDITING_CORNERS or (state == State.WORKING and box.isChecked())
        if box.isChecked() != want:
            box.blockSignals(True)
            box.setChecked(want)
            box.blockSignals(False)
        self.update_steps()

    def update_steps(self) -> None:
        connected = self.session is not None
        self.win.set_steps(steps(self.state, has_measurement=self.record is not None, connected=connected,
                                 applied=self.applied, verdict=self.verdict, adjusted=self.adjusted))
        self.win.set_undo_available(connected and bool(self.undo_stack),
                                    connected and self.changed and self.start_snapshot is not None)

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
        if isinstance(exc, Cancelled):
            self.win.log(str(exc) or "中止しました", "warn")
            return
        code = int(exit_code(exc))
        if isinstance(exc, ConsistencyError):
            msg = "\n".join(f"・{p}" for p in exc.problems)
        else:
            msg = str(exc) or type(exc).__name__
        hint = getattr(exc, "rollback_note", "")
        if not hint and self.last_snapshot:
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
        self.set_flip(self.flip_from_scene_file(), "シーンファイル")

    def flip_from_scene_file(self) -> tuple[bool, bool] | None:
        """OBS の終了中でも表示の向きを OBS に合わせるため、シーンファイルからシーンアイテムの反転を読む。"""
        try:
            path = self.platform.obs_paths.collection_path(self.cfg.obs.collection or None)
            return SceneCollection.load(path).item_flip(self.cfg.target.source_name, self.cfg.obs.scene or None)
        except (OSError, LookupError, ValueError):
            return None

    FLIP_LABELS = {(True, True): "180° 回転", (True, False): "左右反転", (False, True): "上下反転"}

    def set_flip(self, flip: tuple[bool, bool] | None, source: str) -> None:
        """プレビュー（カメラ・計測結果・OBS 出力・台形補正）を OBS のシーンアイテムと同じ向きで表示する。"""
        if flip is None or tuple(flip) == self.flip:
            return
        self.flip = tuple(flip)
        w = self.win
        for v in (w.camera_view, w.measured_view, w.obs_view, w.corner_editor):
            v.set_flip(*self.flip)
        label = self.FLIP_LABELS.get(self.flip)
        w.log(f"表示の向き: OBS のシーンアイテムに合わせて{label}して表示します（{source}。計測・確認の座標は変わりません）"
              if label else f"表示の向き: 反転なし（{source}）")

    def show_record(self, rec: MeasurementRecord) -> None:
        w = self.win
        r = rec.perspective_rect
        w.set_status(measurement=f"{rec.timestamp}{'（' + rec.label + '）' if rec.label else ''}"
                     + (f"  R {r.w}×{r.h}" if r else f"  外接矩形 {rec.bbox.w}×{rec.bbox.h}"))
        w.set_crop(rec.crop_for(self.cfg.mode) if (r or not self.perspective) else rec.bbox, rec.frame_size)
        img = self._read_image(rec, "frame") if rec.images.get("frame") else self._read_image(rec, "overlay")
        if img is None:
            w.measured_view.set_image(None)
            w.measured_view.set_overlays([])
            w.measured_view.set_badge("")
            w.measured_info.setText("")
            w.log("計測時の画像がありません（計測し直すと表示されます）", "warn")
            return
        self._frame_img = img
        self.show_measured_view()
        if rec.perspective and rec.images.get("frame"):
            w.corner_editor.set_image(img)
            w.corner_editor.set_corners(current_quad(rec))
            w.corner_editor.rect_r = ((r.x, r.y), (r.x + r.w, r.y + r.h))

    @staticmethod
    def _read_image(rec: MeasurementRecord, key: str):
        path = rec.images.get(key)
        return cv2.imread(path) if path and Path(path).exists() else None

    def show_measured_view(self) -> None:
        """計測結果のタブ: 計測時の画像（四隅・外接矩形）か、補正の予測（R）を表示する。"""
        rec, w = self.record, self.win
        if rec is None or self._frame_img is None:
            return
        b, r = rec.bbox, rec.perspective_rect
        if w.measured_mode.currentIndex() == 1:
            sim = self._read_image(rec, "rectified_sim") if r else None
            if sim is None:
                w.measured_view.set_image(None)
                w.measured_view.set_overlays([])
                w.measured_info.setText("補正の予測の画像がありません（台形補正を計算できなかったか、古い計測結果）")
                return
            w.measured_view.set_image(sim)
            w.measured_view.set_overlays([Overlay("rect", [(r.x, r.y), (r.x + r.w, r.y + r.h)], CYAN, 2,
                                                  f"R（OBS で映す範囲）{r.w}×{r.h}")])
            pr = rec.prediction or {}
            w.measured_info.setText("予測（補正後に再検出）: " + (pr["error"] if "error" in pr else
                                    f"四隅のずれ 最大 {pr.get('max_err', float('nan')):.2f}px（{pr.get('verdict', '—')}）"))
        else:
            quad = current_quad(rec) if rec.perspective else [
                tuple(rec.markers["corners"][str(rec.markers["positions"][p])])
                for p in ("top-left", "top-right", "bottom-right", "bottom-left")]
            w.measured_view.set_image(self._frame_img)
            w.measured_view.set_overlays([Overlay("poly", quad, YELLOW, 2, "外側の四隅"),
                                          Overlay("rect", [(b.x, b.y), (b.x + b.w, b.y + b.h)], GREEN, 2,
                                                  "外接矩形（補正なし）")])
            w.measured_info.setText(f"外接矩形 x={b.x} y={b.y} w={b.w} h={b.h}"
                                    + (f"  R {r.w}×{r.h}" if r else ""))
        w.measured_view.set_badge(f"計測 {rec.timestamp}")

    def show_obs_status(self, st: ObsStatus, *, log: bool = True) -> None:
        self.obs_status = st
        self.set_flip(st.item_flip, "OBS")
        self.win.set_status(obs=f"接続済み（OBS {st.obs_version}"
                            + ("、Studio モード" if st.studio_mode else "")
                            + ("、録画中" if st.recording else "") + ("、配信中" if st.streaming else "") + "）")
        self._update_obs_info()
        if st.crop_enabled and st.crop is not None and not self._adjust_open:   # スピンボックスを OBS の値に合わせる
            self.win.set_crop(st.crop, self.record.frame_size if self.record else None)
        if not log:
            return
        order = "OK" if not st.order_problems else "NG（" + "; ".join(st.order_problems) + "）"
        p = st.perspective
        persp = ("なし" if p is None else
                 f"{'有効' if p.enabled else '無効'}・シェーダー {p.version}・"
                 f"{'単位行列' if st.perspective_identity else '補正中'}")
        out = f"{st.source_size[0]}×{st.source_size[1]}" + ("（クロップ後）" if st.crop_enabled else "")
        self.win.log(f"OBS: ソース {st.source!r} の出力 {out}  フィルタの順序 {order}"
                     f"  射影補正 {persp}  クロップ {render.rect(st.crop)}", "ok" if not st.order_problems else "warn")
        for n in st.notes:
            self.win.log(n, "warn")

    # ------------------------------------------------------------ OBS の起動・接続

    def _flow(self) -> RunFlow:
        return RunFlow(self.cfg, self.platform, self.store, self.ui, connect_fn=self.connect_fn, settle_s=self.settle_s)

    def _open_ws(self):
        """新しい websocket 接続（OBS の出力のプレビューも別の接続でこれを使う）。"""
        return self.connect_fn(self.cfg) if self.connect_fn else connect(self.cfg, self.platform, wait=True)

    def _open_session(self, ws):
        try:
            session = ObsSession(self.cfg, ws, source_adapter=self.platform.source_adapter, settle_s=self.settle_s)
            return ws, session, session.status()
        except BaseException:
            ws.disconnect()
            raise

    def connect_obs(self, launch: bool = False) -> None:
        """OBS に接続する（launch=True なら確認のうえ起動し、ソースの映像が来るまで待つ）。"""
        if self.connecting or self.ws is not None:
            return
        self.connecting = True
        self.win.log("OBS を起動します…" if launch else "OBS に接続しています…")

        def task():
            ws = self._flow().start_obs(True, 0) if launch else self._open_ws()
            return self._open_session(ws)

        def done(result):
            self.connecting = False
            self.ws, self.session, st = result
            self.set_state(State.CONNECTED)
            self.show_obs_status(st)
            self.start_obs_preview()
            self.win.show_tab("obs")

        def fail(exc):
            self.connecting = False
            self.set_state(self.idle_state())
            if launch:
                self.win.set_status(obs="起動中（接続できません）" if self.platform.obs_process.is_running() else "終了中")
                self.show_error(exc)
            else:
                self.win.set_status(obs="起動中（接続できません）")
                self.win.log(f"OBS に接続できません: {exc}", "warn")

        self.set_state(State.LAUNCHING)
        self.win.set_busy_message("OBS の起動を待っています…" if launch else "OBS に接続しています…")
        self.runner.submit(task, lambda r: (self.win.set_busy_message(""), done(r)),
                           lambda e: (self.win.set_busy_message(""), fail(e)))

    def disconnect_obs(self, reason: str = "") -> None:
        self.stop_obs_preview()
        ws = self.ws
        self.ws = self.session = self.obs_status = None
        if ws is not None:
            self.runner.submit(lambda: ws.disconnect())
        self.win.obs_view.set_image(None)
        self.win.obs_info.setText("")
        if reason:
            self.win.log(reason, "warn")

    # ------------------------------------------------------------ OBS の出力のプレビュー

    def start_obs_preview(self) -> None:
        if self.obs_preview is not None:
            return
        self._obs_times = []
        w = ObsPreviewWorker(self._open_ws, self.cfg.target.source_name, fps=self.obs_preview_fps)
        w.frame_ready.connect(self.on_obs_frame)
        w.failed.connect(self.on_obs_preview_failed)
        w.finished.connect(w.deleteLater)
        self.obs_preview = w
        w.start()

    def stop_obs_preview(self, wait_ms: int = 0) -> None:
        w, self.obs_preview = self.obs_preview, None
        if w is not None:
            w.frame_ready.disconnect(self.on_obs_frame)
            w.stop()
            if wait_ms:
                w.wait(wait_ms)

    def on_obs_frame(self, img) -> None:
        if self.obs_preview is None:
            return
        now = time.monotonic()
        self._obs_times = [t for t in self._obs_times if now - t < 3.0] + [now]
        self.win.obs_view.set_image(img)
        self._update_obs_info()

    def _update_obs_info(self) -> None:
        st, ts = self.obs_status, self._obs_times
        fps = (len(ts) - 1) / (ts[-1] - ts[0]) if len(ts) > 1 and ts[-1] > ts[0] else 0.0
        size = f"{st.source_size[0]}×{st.source_size[1]}" + ("（クロップ後）" if st.crop_enabled else "") if st else "—"
        self.win.obs_info.setText(f"OBS の出力 {size}  {fps:.1f}fps")

    def on_obs_preview_failed(self, exc: BaseException) -> None:
        self.obs_preview = None
        self.win.log(f"OBS の出力のプレビューを止めました: {exc}", "warn")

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
        self._closing_ok = True
        self.poll.stop()
        self.ui.cancel.set()
        if self.camera is not None:
            self._after_camera = None
            self.camera.stop()
            self.camera.wait(5000)
        self.stop_obs_preview(wait_ms=5000)
        self.disconnect_obs()
        self.runner.shutdown()

    # ------------------------------------------------------------ 操作

    def on_action(self, name: str) -> None:
        handlers = {
            "preview": lambda: self.stop_preview() if self.camera is not None else self.start_preview(),
            "measure": self.measure,
            "measured_view": self.show_measured_view,
            "markers": self.generate_markers,
            "launch_obs": self.launch_obs,
            "apply": self.apply,
            "verify": self.verify,
            "layout": self.layout,
            "restore": self.undo,
            "restore_start": self.revert_to_start,
            "restore_pick": self.restore_pick,
            "perspective_install": lambda: self.perspective_filter("install"),
            "perspective_reinstall": lambda: self.perspective_filter("reinstall"),
            "perspective_remove": lambda: self.perspective_filter("remove"),
            "scene_write": self.scene_write,
            "crop_reset": self.crop_reset,
            "crop_save": self.crop_save,
            "corner_reset": self.corner_reset,
            "corner_save": lambda: self.corner_save(),
            "open_state_dir": lambda: QMessageBox.information(
                self.win, "状態ファイルの場所",
                f"{self.store.root}\n（最新の計測結果、履歴、スナップショット、画像、ログ）"),
            "help": lambda: QMessageBox.information(self.win, "使い方", "docs/manual-test-gui.md（GUI の手順）を参照してください。"),
        }
        fn = handlers.get(name)
        if fn is None:
            self.win.log(f"未対応の操作です: {name}", "warn")
            return
        fn()

    def ask(self, kind: str, title: str, message: str, detail: str = "", ok: str = "実行") -> bool:
        """UI スレッドでの確認（種類ごとに省略できる）。キャンセルしたらログに残す。"""
        if not self.policy.should_ask(kind):
            self.win.log(f"（確認を省略）{title}")
            return True
        answer = dialogs.ask(self.win, self.policy, kind, title, message, detail, ok)
        if not answer:
            self.win.log(f"{title}: キャンセルしました", "warn")
        return answer

    # ------------------------------------------------------------ カメラのプレビュー

    def start_preview(self) -> None:
        if self.camera is not None or self.runner.busy:
            return
        if self.platform.obs_process.is_running():
            self.win.log("OBS が起動中のため、カメラを開けません（OBS を終了してからプレビュー・計測します）", "warn")
            self.set_state(self.idle_state())
            return
        self._camera_error = None
        self._frame_times = []
        cam = CameraPreviewWorker(LivePreview(self.cfg, self.platform, self.store, self.ui, fps=self.live_fps))
        cam.frame_ready.connect(self.on_live_frame)
        cam.failed.connect(self.on_preview_failed)
        cam.finished.connect(self.on_preview_finished)
        self.camera = cam
        self.set_state(State.PREVIEWING)
        self.win.show_tab("camera")
        cam.start()

    def stop_preview(self, then: Callable | None = None) -> None:
        """プレビューを止める。カメラを解放したあと（スレッドの終了後）に then を呼ぶ。"""
        if self.camera is None:
            if then:
                then()
            return
        self._after_camera = then
        self.camera.stop()

    def on_live_frame(self, img, info: LiveInfo) -> None:
        if self.camera is None:
            return
        now = time.monotonic()
        self._frame_times = [t for t in self._frame_times if now - t < 2.0] + [now]
        fps = (len(self._frame_times) - 1) / (now - self._frame_times[0]) if len(self._frame_times) > 1 else 0.0
        v, s = self.win.camera_view, info.scale
        v.set_image(img)
        ovs = []
        for mid, cs in info.markers.items():
            color = GREEN if mid in info.ids and len(cs) == 1 else RED
            for c in cs:
                ovs.append(Overlay("poly", [(x * s, y * s) for x, y in c], color, 2, f"ID {mid}"))
        if info.quad:
            ovs.append(Overlay("poly", [(x * s, y * s) for x, y in info.quad], YELLOW, 2, "外側の四隅"))
            ovs.append(Overlay("points", [(x * s, y * s) for x, y in info.quad], YELLOW, 3))
        v.set_overlays(ovs)
        ok = "  計測できます" if info.ready else ""
        v.set_badge(f"ライブ {fps:.1f}fps  {info.summary()}{ok}")

    def on_preview_failed(self, exc: BaseException) -> None:
        self._camera_error = exc

    def on_preview_finished(self) -> None:
        cam, self.camera = self.camera, None
        if cam is not None:
            cam.deleteLater()
        self.win.camera_view.set_badge("停止中")
        then, self._after_camera = self._after_camera, None
        err, self._camera_error = self._camera_error, None
        if err is not None:
            self.set_state(self.idle_state())
            self.show_error(err)
            return
        if then:
            then()
        elif self.state == State.PREVIEWING:
            self.set_state(self.idle_state())
            self.win.log("カメラのプレビューを止めました（カメラは解放済み）")

    # ------------------------------------------------------------ 計測

    def measure(self, runs: int = 1, label: str = "") -> None:
        """プレビュー中なら止めてカメラを解放してから計測する（作業スレッド）。"""
        if self.camera is not None:
            self.win.log("プレビューを止めて、カメラを解放してから計測します")
            self.stop_preview(then=lambda: self.measure(runs, label))
            return
        back = self.idle_state()
        m = Measurer(self.cfg, self.platform, self.store, self.ui)
        self.win.log("計測を始めます")
        self.run(lambda: m.measure(runs, label), busy=State.MEASURING, back=back, done=self.on_measured,
                 message=f"計測中…（{self.cfg.measure.measure_frames} フレーム）")

    def on_measured(self, res: MeasureResult) -> None:
        self.record = res.record
        self.win.measured_mode.blockSignals(True)
        self.win.measured_mode.setCurrentIndex(0)
        self.win.measured_mode.blockSignals(False)
        self.show_record(res.record)
        for line in render.measurement(res).splitlines():
            level = "warn" if line.startswith("WARN") else "info"
            self.win.log(line, level)
        pr = res.record.prediction or {}
        if res.record.perspective is not None and "error" not in pr:
            self.win.log(f"計測しました（補正の予測 {pr.get('verdict', '—')}）", "ok")
        else:
            self.win.log("計測しました（台形補正は計算できませんでした。警告を確認してください）"
                         if self.perspective and res.record.perspective is None else "計測しました",
                         "warn" if self.perspective and res.record.perspective is None else "ok")
        self.set_state(State.MEASURED)
        self.win.show_tab("measured")

    # ------------------------------------------------------------ マーカーの生成

    def generate_markers(self) -> None:
        dlg = dialogs.MarkersDialog(self.win, str(self.store.root / "markers"))
        if not dlg.exec():
            return
        size, dpi, out = dlg.size_mm.value(), dlg.dpi.value(), Path(dlg.out.text()).expanduser()
        self.make_markers(size, dpi, out)

    def make_markers(self, size_mm: float, dpi: int, out_dir: Path) -> None:
        def done(res: amk.MarkersResult) -> None:
            for line in res.lines():
                self.win.log(line)
            self.win.log(amk.PRINT_NOTE, "ok")
            self.set_state(back)
        back = self.state
        self.run(lambda: amk.generate(self.cfg.markers, size_mm, dpi, out_dir), done=done, back=back,
                 message="マーカーを作成しています…")

    # ------------------------------------------------------------ OBS の起動（段階 3-5）

    def launch_obs(self) -> None:
        if self.platform.obs_process.is_running():
            self.connect_obs()           # 既に起動している: 接続だけ
        else:
            self.connect_obs(launch=True)   # 起動の確認は RunFlow.start_obs（kind="launch_obs"）

    # ------------------------------------------------------------ OBS への操作（作業スレッド）

    def obs_task(self, fn: Callable, done: Callable, message: str) -> None:
        """fn(session) を作業スレッドで実行し、終わったら OBS の状態を取り直して done(result) を呼ぶ。"""
        if self.session is None:
            self.win.log("OBS に接続していません", "warn")
            return
        session, back = self.session, self.state
        self._close_adjust()

        def task():
            result = fn(session)
            return result, session.status()

        def ok(r):
            result, st = r
            self.show_obs_status(st, log=False)
            done(result)
            if self.state == State.WORKING:
                self.set_state(back)
            self.update_steps()

        def err(exc):
            self.set_state(back)
            self.update_steps()
            self.show_error(exc)

        self.set_state(State.WORKING)
        self.win.set_busy_message(message)
        self.runner.submit(task, lambda r: (self.win.set_busy_message(""), ok(r)),
                           lambda e: (self.win.set_busy_message(""), err(e)))

    # ------------------------------------------------------------ 作業のスナップショット（作業スレッドで呼ぶ）

    def _begin(self, session: ObsSession) -> None:
        """最初に OBS を変える直前の状態を保存する（作業につき 1 つ）。"""
        if self.start_snapshot is None:
            self.start_snapshot = self.store.save_snapshot(session.snapshot())

    def _push(self, session: ObsSession, kind: str) -> Path:
        """操作の直前の状態を保存して取り消しの一覧に積む。"""
        self._begin(session)
        path = self.store.save_snapshot(session.snapshot())
        self.undo_stack.append((kind, path))
        self.last_snapshot = path
        self.changed = True
        return path

    def _transition_for(self, what: str) -> bool:
        """Studio モードでは常にトランジションする。配信・録画中だけ確認する（UI スレッド）。"""
        st = self.obs_status
        if st is None or not st.studio_mode:
            return False
        if st.recording or st.streaming:
            return dialogs.ask_transition(self.win, what)
        return True

    @staticmethod
    def _restore_and_transition(session: ObsSession, snap, transition: bool) -> list[str]:
        items = session.restore(snap)
        if transition:
            session.ws.trigger_studio_transition()
            items.append("トランジション")
        return items

    # ------------------------------------------------------------ 適用・確認・配置

    def on_anchor_changed(self, anchor: str) -> None:
        self.anchor = anchor
        self.win.set_status(layout=ANCHOR_LABELS.get(anchor, anchor) + "（「配置」で反映）")

    def apply_info(self, rec: MeasurementRecord) -> dialogs.ApplyInfo:
        mode, st = self.cfg.mode, self.obs_status
        filter_action = ""
        if mode == CropMode.PERSPECTIVE and st is not None:
            if st.perspective is None:
                filter_action = "install"
            elif not st.perspective.up_to_date:
                filter_action = "reinstall"
        return dialogs.ApplyInfo(
            measurement=f"{rec.timestamp}{'（' + rec.label + '）' if rec.label else ''}",
            mode="台形補正（perspective）" if mode == CropMode.PERSPECTIVE else "補正なし（bbox）",
            crop=render.rect(rec.crop_for(mode)), anchor=self.anchor, anchors=dict(ANCHOR_LABELS),
            filter_action=filter_action, studio=bool(st and st.studio_mode),
            output_active=bool(st and (st.recording or st.streaming)), layout=self.cfg.layout.enabled,
            unsaved_adjust=self.crop_dirty or self.corners_dirty)

    def apply(self) -> None:
        rec, mode = self.record, self.cfg.mode
        if rec is None:
            self.win.log("計測結果がありません", "warn")
            return
        try:
            info = self.apply_info(rec)
        except StoreError as e:            # 台形補正の結果がない計測結果など
            self.show_error(e)
            return
        if self.apply_choice is not None and not self.policy.should_ask("apply") and not info.output_active:
            choice = self.apply_choice
            self.win.log(f"（確認を省略）適用: 配置 {choice.anchor}")
        else:
            choice, skip = dialogs.ask_apply(self.win, info, allow_skip=not info.output_active)
            if choice is None:
                self.win.log("適用: 中止しました", "warn")
                return
            self.apply_choice = choice
            if skip:
                self.policy.skip("apply")
        anchor = choice.anchor
        transition = info.studio and choice.transition
        if anchor != self.anchor:
            self.win.set_anchor(anchor)
            self.anchor = anchor
        layout = self.cfg.layout.enabled

        def fn(session):
            self._begin(session)
            self.changed = True
            if mode == CropMode.PERSPECTIVE:
                pf = session.perspective
                fst = pf.status()
                if not fst.exists:
                    pf.install(enabled=True, outside_black=self.cfg.perspective.outside_black)
                    self.ui.info(f"射影補正のフィルタ {pf.name!r} を追加しました")
                elif not fst.up_to_date:
                    pf.reinstall()
                    self.ui.info(f"射影補正のフィルタ {pf.name!r} を作り直しました")
            applier = Applier(self.cfg, session, self.store, self.ui)
            try:
                res = applier.apply(rec, mode, layout=layout, anchor=anchor, transition=transition)
            except BaseException as e:
                snap = applier.snapshot_path
                if snap is not None:           # OBS を変え始めた後の失敗: 適用前に戻す
                    try:
                        session.restore(self.store.load_snapshot(snap))
                        e.rollback_note = f"適用前の状態に自動で戻しました（{snap}）。"
                    except Exception as e2:     # noqa: BLE001
                        e.rollback_note = (f"適用前の状態に戻せませんでした（{e2}）。「元に戻す」→「スナップショットの"
                                           f"一覧から選ぶ」で {snap} を選んでください。")
                raise
            self.undo_stack.append(("apply", res.snapshot))
            self.last_snapshot = res.snapshot
            return res

        def done(res: ApplyResult):
            self.applied = True
            self.crop_dirty = False
            self.corners_dirty, self.editing_rec = False, None
            self.verdict = ""
            self.win.set_verdict("")
            for line in render.apply_result(res).splitlines():
                self.win.log(line, "ok" if res.size_ok and not line.startswith("WARN") else "warn")
            for w in res.warnings:
                self.win.log(w, "warn")
            self.win.log(f"適用前の状態: {res.snapshot}（「元に戻す」で取り消せます）")
            self.win.set_status(layout=ANCHOR_LABELS.get(anchor, anchor))
            self.win.show_tab("obs")

        self.obs_task(fn, done, "適用しています…")

    def verify(self) -> None:
        rec, mode = self.working_record, self.cfg.mode
        if rec is None:
            self.win.log("計測結果がありません", "warn")
            return
        if not self.ask("verify", "確認（verify）", "Crop/Pad を数秒外して原寸で撮影し、マーカーを再検出します。",
                        "その間、出力（プレビュー・プログラム）にクロップ前の映像が映ります。配信・録画中は実行できません。",
                        "確認"):
            return

        def done(res: VerifyResult):
            j = res.judgement
            self.verdict = j.verdict
            self.win.set_verdict(j.verdict, f"四隅のずれ 最大 {j.max_err}px  倍率 {j.scale:.5f}  残差 最大 {j.residual}px")
            for line in render.verify_result(res).splitlines():
                level = "warn" if line.startswith("WARN") else ("ok" if res.ok else "error") if line.startswith("確認") \
                    else "info"
                self.win.log(line, level)

        self.obs_task(lambda session: Verifier(self.cfg, session, self.store).verify(rec, mode), done, "確認しています…")

    def layout(self) -> None:
        anchor = self.anchor
        transition = self._transition_for("配置")

        def fn(session):
            snap = self._push(session, "layout")
            return snap, session.layout(anchor, transition)

        def done(r):
            snap, lo = r
            self.win.log(f"配置しました（{anchor}）: {render.box(lo.box)}"
                         + ("" if not lo.studio_mode else ("（トランジション済み）" if lo.transitioned else
                                                           "（Studio モード: プレビューのみ。プログラムへはトランジション）")),
                         "ok")
            self.win.log(f"配置前の状態: {snap}（「元に戻す」で取り消せます）")
            self.win.set_status(layout=ANCHOR_LABELS.get(anchor, anchor))

        self.obs_task(fn, done, "配置しています…")

    # ------------------------------------------------------------ 取り消し（元に戻す）

    KIND_LABELS = {"apply": "適用", "layout": "配置", "filter": "射影補正のフィルタ", "restore": "一覧からの復元",
                   "adjust": "映す範囲の微調整",
                   "corners": "台形補正の手動調整"}

    def undo(self) -> None:
        """直前の操作を取り消す（押すたびに 1 つ前へ）。"""
        if not self.undo_stack:
            self.win.log("取り消す操作がありません（「スナップショットの一覧から選ぶ」で過去の状態に戻せます）", "warn")
            return
        kind, path = self.undo_stack[-1]
        label = self.KIND_LABELS.get(kind, kind)
        try:
            snap = self.store.load_snapshot(path)
        except StoreError as e:
            self.show_error(e)
            return
        if not self.ask("restore", "元に戻す", f"直前の操作（{label}）を取り消します。",
                        "射影補正（行列・有効状態）、Crop/Pad、シーンアイテムの配置を、その操作の前の状態に戻します。", "取り消す"):
            return
        transition = self._transition_for("取り消し")

        def done(items):
            if self.undo_stack and self.undo_stack[-1] == (kind, path):
                self.undo_stack.pop()
            self.applied = any(k == "apply" for k, _ in self.undo_stack)
            self.adjusted = any(k == "adjust" for k, _ in self.undo_stack)
            self.crop_dirty = self.crop_dirty and self.adjusted
            if kind == "corners":                         # 四隅も、その操作の前の計測結果に戻す
                self.editing_rec = self._corner_recs.pop(path, None)
                self.corners_dirty = not self._same_correction(self.editing_rec, self.record)
                self._show_corners()
            self.verdict = ""
            self.win.set_verdict("")
            self.win.log(f"取り消しました（{label}）: " + "、".join(items), "ok")
            self.store.log({"cmd": "restore", "snapshot": str(path), "done": items, "gui": "undo"})

        self.obs_task(lambda session: self._restore_and_transition(session, snap, transition), done, "取り消しています…")

    def revert_to_start(self, then: Callable | None = None) -> None:
        """開始時の状態に戻す（すべて取り消す）。then は戻せたあとに呼ぶ（閉じるときに使う）。"""
        if self.start_snapshot is None or not self.changed:
            self.win.log("この作業ではまだ OBS を変えていません", "warn")
            return
        path = self.start_snapshot
        try:
            snap = self.store.load_snapshot(path)
        except StoreError as e:
            self.show_error(e)
            return
        if then is None and not self.ask("restore", "開始時に戻す", "この作業で OBS に行った変更をすべて取り消します。",
                                         f"作業の開始時の状態（{path.name}）に戻します。", "すべて取り消す"):
            return
        transition = self._transition_for("取り消し")

        def done(items):
            self.undo_stack.clear()
            self.changed = self.applied = self.adjusted = self.crop_dirty = self.corners_dirty = False
            self.editing_rec = None
            self._corner_recs.clear()
            self._show_corners()
            self.verdict = ""
            self.win.set_verdict("")
            self.win.log("開始時の状態に戻しました: " + "、".join(items), "ok")
            self.store.log({"cmd": "restore", "snapshot": str(path), "done": items, "gui": "start"})
            if then:
                then()

        self.obs_task(lambda session: self._restore_and_transition(session, snap, transition), done,
                      "開始時の状態に戻しています…")

    def restore_pick(self) -> None:
        """スナップショットの一覧から選んで戻す（過去の作業のものも選べる。この操作も取り消せる）。"""
        snaps = self.store.snapshots()
        if not snaps:
            self.win.log("スナップショットがありません", "warn")
            return
        items = [str(p) for p in snaps[:20]]
        choice, ok = QInputDialog.getItem(self.win, "元に戻す", "スナップショット（新しい順）", items, 0, False)
        if not ok:
            return
        path = Path(choice)
        try:
            snap = self.store.load_snapshot(path)
        except StoreError as e:
            self.show_error(e)
            return
        if not self.ask("restore", "元に戻す", f"{path.name}（{snap.timestamp}）の状態に戻します。",
                        "射影補正（行列・有効状態）、Crop/Pad、シーンアイテムの配置をまとめて戻します。", "戻す"):
            return
        transition = self._transition_for("復元")

        def fn(session):
            self._push(session, "restore")
            return self._restore_and_transition(session, snap, transition)

        def done(items):
            self.verdict = ""
            self.win.set_verdict("")
            self.win.log("戻しました: " + "、".join(items), "ok")
            self.store.log({"cmd": "restore", "snapshot": str(path), "done": items, "gui": "pick"})

        self.obs_task(fn, done, "元に戻しています…")

    def perspective_filter(self, action: str) -> None:
        what, detail = {
            "install": ("追加", "カメラのソースの先頭に追加します（単位行列＝素通し）。シーンコレクションが変わります。"),
            "reinstall": ("作り直し", "シェーダーの版を更新します。行列と有効状態は引き継ぎます。"),
            "remove": ("削除", "シーンコレクションが変わります。台形補正は使えなくなります。取り消しでは元に戻りません"
                              "（追加し直す必要があります）。"),
        }[action]
        if not self.ask("perspective_filter", "射影補正のフィルタ", f"射影補正のフィルタを{what}します。", detail, what):
            return

        def fn(session):
            self._push(session, "filter")
            pf = session.perspective
            if action == "install":
                pf.install(enabled=True, outside_black=self.cfg.perspective.outside_black)
            elif action == "reinstall":
                pf.reinstall()
            else:
                pf.remove()
            return what

        self.obs_task(fn, lambda w: (self.win.log(f"射影補正のフィルタを{w}しました", "ok"),
                                     self.show_obs_status(self.obs_status)), f"射影補正のフィルタを{what}しています…")

    # ------------------------------------------------------------ 映す範囲の微調整（3-6）

    def on_crop_edited(self, rect: CropRect) -> None:
        """スピンボックスの変更（UI スレッド）。続けて変更している間は 1 つの取り消しにまとめる。"""
        if self.session is None or self.state != State.CONNECTED:
            return
        if not self._adjust_open:
            self._adjust_open = True
            self._adjust_push = True
            self._adjust_transition = self._transition_for("微調整")
        self._pending_crop = rect
        self._settle_timer.stop()
        self._crop_timer.start()

    def _flush_crop(self) -> None:
        """待っている変更を OBS に送る（作業スレッド）。送っている間の変更は、終わってから最後の値だけ送る。"""
        if self._crop_inflight or self._pending_crop is None or self.session is None:
            return
        rect, self._pending_crop = self._pending_crop, None
        session, push = self.session, self._adjust_push
        self._adjust_push = False
        frame = self.record.frame_size if self.record else None
        anchor, layout = self.anchor, self.cfg.layout.enabled

        def fn():
            if push:
                self._push(session, "adjust")
            clamped, warnings = rect.clamp(*frame) if frame else (rect, [])
            size = session.set_crop(clamped)
            lo = session.layout(anchor, transition=False) if layout else None
            return clamped, tuple(size), warnings, lo

        def done(r):
            self._crop_inflight = False
            clamped, size, warnings, _ = r
            if clamped != rect and self._pending_crop is None:
                self.win.set_crop(clamped)
            for w in warnings:
                self.win.log(w, "warn")
            if self.obs_status is not None:
                self.obs_status.crop, self.obs_status.source_size, self.obs_status.crop_enabled = clamped, size, True
                self._update_obs_info()
            self.adjusted = self.crop_dirty = True
            self.update_steps()
            if self._pending_crop is not None:
                self._flush_crop()
            else:
                self._settle_timer.start()

        def err(exc):
            self._crop_inflight = False
            self._pending_crop = None
            self._close_adjust()
            self.show_error(exc)

        self._crop_inflight = True
        self.runner.submit(fn, done, err)

    def _finish_adjust(self) -> None:
        """変更が落ち着いた: ログに残し、Studio モードならトランジションする。"""
        if self._crop_inflight or self._pending_crop is not None:
            self._settle_timer.start()
            return
        transition, self._adjust_transition = self._adjust_transition, False
        self._adjust_open = False
        c = self.win.crop()
        self.win.log(f"映す範囲: x={c.x} y={c.y} w={c.w} h={c.h}（保存していません。「保存」で計測結果に保存）")
        if transition and self.session is not None:
            session = self.session
            self.runner.submit(lambda: session.ws.trigger_studio_transition(), None,
                               lambda e: self.win.log(f"トランジションに失敗しました: {e}", "warn"))

    def _close_adjust(self) -> None:
        """ほかの操作を始める前に、微調整の区切りをつける（待っている変更は捨てない: 先に送る）。"""
        self._crop_timer.stop()
        self._settle_timer.stop()
        if self._pending_crop is not None and not self._crop_inflight:
            self._flush_crop()
        self._adjust_open = False
        self._adjust_transition = False
        self._quad_timer.stop()
        self._corner_settle.stop()
        if self._pending_quad is not None and not self._quad_inflight:
            self._flush_quad()
        self._corner_open = False
        self._corner_transition = False

    def measured_crop(self) -> CropRect | None:
        rec = self.record
        if rec is None:
            return None
        return rec.measured_rect if self.perspective and rec.perspective else rec.bbox

    def crop_reset(self) -> None:
        """計測値（台形補正なら計測した R、補正なしなら外接矩形）に戻す。"""
        rect = self.measured_crop()
        if rect is None:
            self.win.log("計測結果がありません", "warn")
            return
        self.win.set_crop(rect)
        self.win.log(f"計測値に戻します: x={rect.x} y={rect.y} w={rect.w} h={rect.h}")
        self.on_crop_edited(rect)

    def crop_save(self) -> None:
        """今の映す範囲を計測結果として保存する（次の適用で使われる。CLI の adjust の save と同じ）。"""
        rec = self.record
        if rec is None:
            self.win.log("計測結果がありません", "warn")
            return
        rect, mode = self.win.crop(), self.cfg.mode
        try:
            new = rec.with_crop(mode, rect)
        except StoreError as e:
            self.show_error(e)
            return
        store = self.store

        def fn():
            path = store.save_measurement(new)
            store.log({"cmd": "adjust-save", "mode": mode.value, "rect": vars(rect), "history": str(path), "gui": True})
            return store.load_measurement(path), path

        def done(r):
            self.record, path = r
            self.crop_dirty = False
            self.show_record(self.record)
            self.win.log(f"保存しました: x={rect.x} y={rect.y} w={rect.w} h={rect.h}（次の適用で使われます。{path}）", "ok")
            self.set_state(back)

        back = self.state
        self.run(fn, done=done, back=back, message="保存しています…")

    # ------------------------------------------------------------ 台形補正の手動調整（3-7）

    @property
    def working_record(self) -> MeasurementRecord | None:
        """確認（verify）に使う計測結果: 四隅を動かして保存していなければ、動かした結果（決定 2）。"""
        return self.editing_rec if (self.corners_dirty and self.editing_rec is not None) else self.record

    def _show_corners(self) -> None:
        rec = self.working_record
        if rec is None or not rec.perspective:
            return
        ed, r = self.win.corner_editor, rec.perspective_rect
        ed.set_corners(current_quad(rec))
        ed.rect_r = ((r.x, r.y), (r.x + r.w, r.y + r.h))
        ed.update()

    def on_corner_toggle(self, on: bool) -> None:
        if on:
            self.start_corner_editing()
        elif self.state == State.EDITING_CORNERS:
            self.stop_corner_editing()

    def _uncheck_corner_box(self, checked: bool = False) -> None:
        box = self.win.corner_box
        box.blockSignals(True)
        box.setChecked(checked)
        box.blockSignals(False)

    def start_corner_editing(self) -> None:
        rec = self.working_record
        reason = ("OBS に接続してから行います" if self.state != State.CONNECTED else
                  "計測結果に台形補正の結果がありません" if rec is None or not rec.perspective else
                  "計測時の画像がありません（計測し直すと使えます）" if not rec.images.get("frame")
                  or self.win.corner_editor.image is None else "")
        if reason:
            self.win.log(f"台形補正の手動調整: {reason}", "warn")
            self._uncheck_corner_box()
            return
        self._close_adjust()
        if self.crop_dirty:
            self.win.log("映す範囲の微調整（保存していない）は、四隅を動かすと R を計算し直すため置き換わります", "warn")
        self.editing_rec = rec
        self._show_corners()
        self.set_state(State.EDITING_CORNERS)
        self.win.show_tab("corners")
        self.win.corner_editor.setFocus()
        self.win.log("台形補正の手動調整を始めました（黄色の四隅をドラッグ、または角を選んで矢印キー。Shift で 10px、"
                     "Tab で次の角）。結果は「OBS 出力」で確認します")

    def stop_corner_editing(self) -> None:
        if self.corners_dirty:
            answer = dialogs.ask_corner_leave(self.win)
            if answer == "cancel":
                self._uncheck_corner_box(True)
                return
            if answer == "save":
                self.corner_save(then=lambda: self.set_state(State.CONNECTED))
                return
        self.set_state(State.CONNECTED)

    def _end_corner_editing(self) -> None:
        """手動調整の状態を抜けるとき（終える・OBS の終了など）。"""
        self._close_adjust()
        self.win.corner_editor.active = None
        if self.corners_dirty:
            self.win.log("台形補正の手動調整を終えました（四隅は保存していません。確認は動かした四隅で行います）", "warn")
        else:
            self.win.log("台形補正の手動調整を終えました")

    def on_corners_edited(self, quad: list) -> None:
        """四隅の変更（UI スレッド）。続けて変更している間は 1 つの取り消しにまとめる。"""
        if self.session is None or self.state != State.EDITING_CORNERS:
            return
        if not self._corner_open:
            self._corner_open = True
            self._corner_push = True
            self._corner_transition = self._transition_for("台形補正の手動調整")
        self._pending_quad = [tuple(p) for p in quad]
        self._corner_settle.stop()
        self._quad_timer.start()

    @staticmethod
    def _same_correction(a: MeasurementRecord | None, b: MeasurementRecord | None) -> bool:
        """台形補正（四隅・行列・R）が同じか。a が None なら「動かしていない」とみなす。"""
        if a is None or a is b:
            return True
        if b is None or not a.perspective or not b.perspective:
            return False
        return (acorners.is_edited(a) == acorners.is_edited(b) and a.perspective_rect == b.perspective_rect
                and np.allclose(a.perspective_matrix, b.perspective_matrix, atol=1e-12)
                and np.allclose(current_quad(a), current_quad(b), atol=1e-9))

    def _recompute(self, base: MeasurementRecord, quad) -> MeasurementRecord:
        measured = acorners.measured_quad(base)
        if max(abs(a - b) for p, q in zip(quad, measured) for a, b in zip(p, q)) < 1e-6:
            return acorners.reset(base)        # 計測した四隅に戻した: 「手動調整なし」の結果にする
        return acorners.recompute(base, quad, max_skew_warn_deg=self.cfg.perspective.max_skew_warn_deg)

    def _flush_quad(self) -> None:
        if self._quad_inflight or self._pending_quad is None or self.session is None or self.editing_rec is None:
            return
        quad, self._pending_quad = self._pending_quad, None
        session, base, push = self.session, self.editing_rec, self._corner_push
        anchor, layout = self.anchor, self.cfg.layout.enabled
        before = self.editing_rec if self.corners_dirty else None

        def fn():
            new = self._recompute(base, quad)          # 計算できなければ OBS を変えずに例外
            if push:
                path = self._push(session, "corners")
                self._corner_recs[path] = before
                self._corner_push = False
            session.set_perspective(new.perspective_matrix)
            size = session.set_crop(new.perspective_rect)
            if layout:
                session.layout(anchor, transition=False)
            return new, tuple(size)

        def done(r):
            self._quad_inflight = False
            new, size = r
            self.editing_rec = new
            self.corners_dirty = not self._same_correction(new, self.record)
            self.adjusted = True
            rr = new.perspective_rect
            self.win.corner_editor.rect_r = ((rr.x, rr.y), (rr.x + rr.w, rr.y + rr.h))
            self.win.corner_editor.update()
            self.win.set_crop(rr, new.frame_size)
            if self.obs_status is not None:
                self.obs_status.crop, self.obs_status.source_size, self.obs_status.crop_enabled = rr, size, True
                self._update_obs_info()
            self.update_steps()
            if self._pending_quad is not None:
                self._flush_quad()
            else:
                self._corner_settle.start()

        def err(exc):
            self._quad_inflight = False
            if isinstance(exc, ValueError):           # PerspectiveError など: 四隅の形が不正。OBS は変えていない
                self.win.log(f"この四隅では補正できません: {exc}", "warn")
                if self._pending_quad is not None:
                    self._flush_quad()
                return
            self._pending_quad = None
            self._close_adjust()
            self.show_error(exc)

        self._quad_inflight = True
        self.runner.submit(fn, done, err)

    def _finish_corners(self) -> None:
        if self._quad_inflight or self._pending_quad is not None:
            self._corner_settle.start()
            return
        transition, self._corner_transition = self._corner_transition, False
        self._corner_open = False
        rec = self.editing_rec
        if rec is not None and rec.perspective:
            r = rec.perspective_rect
            q = "  ".join(f"({x:.1f}, {y:.1f})" for x, y in current_quad(rec))
            self.win.log(f"四隅: {q}  →  R x={r.x} y={r.y} w={r.w} h={r.h}（保存していません）")
            for w in rec.perspective.get("warnings", []):
                self.win.log(w, "warn")
        if transition and self.session is not None:
            session = self.session
            self.runner.submit(lambda: session.ws.trigger_studio_transition(), None,
                               lambda e: self.win.log(f"トランジションに失敗しました: {e}", "warn"))

    def corner_reset(self) -> None:
        """計測した四隅（マーカーの位置）に戻す。"""
        rec = self.editing_rec or self.record
        if rec is None or not rec.perspective or self.state != State.EDITING_CORNERS:
            return
        quad = acorners.measured_quad(rec)
        self.win.corner_editor.set_corners(quad)
        self.win.log("計測した四隅に戻します")
        self.on_corners_edited(quad)

    def corner_save(self, then: Callable | None = None) -> None:
        """動かした四隅を計測結果として保存する（次の適用で使われる）。"""
        rec = self.editing_rec
        if rec is None or not self.corners_dirty:
            self.win.log("保存する変更はありません")
            if then:
                then()
            return
        self._close_adjust()
        store, back = self.store, self.state

        def fn():
            path = store.save_measurement(rec)
            store.log({"cmd": "corners-save", "history": str(path), "edited": acorners.is_edited(rec),
                       "rect": rec.perspective["rect"], "gui": True})
            return store.load_measurement(path), path

        def done(r):
            self.record, path = r
            self.editing_rec = self.record
            self.corners_dirty = False
            self.crop_dirty = False
            self.show_record(self.record)
            self._show_corners()
            self.win.log(f"四隅を保存しました（次の適用で使われます。{path}）", "ok")
            self.set_state(back)
            if then:
                then()

        self.run(fn, done=done, back=back, message="保存しています…")

    # ------------------------------------------------------------ 閉じる

    def can_close(self) -> bool:
        """ウィンドウを閉じてよいか（MainWindow.close_guard）。"""
        if self._closing_ok:
            return True
        if self.runner.busy:
            dialogs.inform(self.win, "obs-autocrop", "作業が終わるまでお待ちください（実行中の作業は中止できません）。")
            return False
        if self.session is not None and self.changed and self.start_snapshot is not None:
            answer = dialogs.ask_close(self.win)
            if answer == "cancel":
                return False
            if answer == "revert":
                self.revert_to_start(then=self._close_now)
                return False
        return True

    def _close_now(self) -> None:
        self._closing_ok = True
        self.win.close()

    # ------------------------------------------------------------ シーンファイルの書き込み（OBS の終了中）

    def scene_write(self) -> None:
        rec = self.record
        if rec is None:
            self.win.log("計測結果がありません（device_id と形式は計測結果から決めます）", "warn")
            return
        flow, back = self._flow(), self.state

        def planned(r):
            sc, changes = r
            self.set_state(back)
            if sc is None:
                return
            dlg = dialogs.SceneWriteDialog(self.win, changes, str(sc.path))
            if not dlg.exec() or not changes:
                return
            if not self.ask("scene_write", "シーンファイルの書き込み", "シーンファイルを書き換えます。",
                            "バックアップを取ってから書き込みます。OBS の起動中は書き込めません。", "書き込む"):
                return
            self.run(lambda: flow.write_scene(sc), back=back, message="シーンファイルを書き込んでいます…",
                     done=lambda b: (self.win.log("シーンファイルを書き込みました", "ok"), self.set_state(back)))

        self.run(lambda: flow.plan_scene_update(rec), back=back, done=planned, message="シーンファイルを読んでいます…")
