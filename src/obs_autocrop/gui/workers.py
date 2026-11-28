"""ワーカースレッド（docs/DESIGN_phase3.md 5.2）。

TaskRunner（UI スレッド側）が関数を TaskWorker（作業スレッド、1 本）に渡し、結果か例外を UI スレッドで受け取る。
OBS への操作はすべてここを通す（同じ websocket 接続を同時に使わない）。
CameraPreviewWorker はカメラのライブプレビュー（段階 3-4）。作業スレッドとは別のスレッドで回す。
ObsPreviewWorker は OBS の出力のプレビュー（段階 3-5）。作業スレッドとは別の websocket 接続を使う。
"""

from __future__ import annotations

import itertools
import time
from typing import Callable

import cv2
import numpy as np

from PyQt6.QtCore import QObject, QThread, pyqtSignal, pyqtSlot


class TaskWorker(QObject):
    finished = pyqtSignal(int, object)    # task_id, 結果
    failed = pyqtSignal(int, object)      # task_id, 例外

    @pyqtSlot(int, object)
    def run(self, task_id: int, fn: Callable) -> None:
        try:
            result = fn()
        except BaseException as e:        # noqa: BLE001  例外はすべて UI に渡して表示する
            self.failed.emit(task_id, e)
        else:
            self.finished.emit(task_id, result)


class TaskRunner(QObject):
    """UI スレッドで使う。submit した関数を作業スレッドで順に実行する。"""

    _submit = pyqtSignal(int, object)
    busy_changed = pyqtSignal(bool)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._ids = itertools.count(1)
        self._callbacks: dict[int, tuple[Callable | None, Callable | None]] = {}
        self.thread = QThread()
        self.thread.setObjectName("obs-autocrop-task")
        self.worker = TaskWorker()
        self.worker.moveToThread(self.thread)
        self._submit.connect(self.worker.run)
        self.worker.finished.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.thread.start()

    @property
    def busy(self) -> bool:
        return bool(self._callbacks)

    def submit(self, fn: Callable, on_done: Callable | None = None, on_error: Callable | None = None) -> int:
        tid = next(self._ids)
        self._callbacks[tid] = (on_done, on_error)
        if len(self._callbacks) == 1:
            self.busy_changed.emit(True)
        self._submit.emit(tid, fn)
        return tid

    def _pop(self, tid: int):
        cbs = self._callbacks.pop(tid, (None, None))
        if not self._callbacks:
            self.busy_changed.emit(False)
        return cbs

    def _on_finished(self, tid: int, result) -> None:
        on_done, _ = self._pop(tid)
        if on_done:
            on_done(result)

    def _on_failed(self, tid: int, exc) -> None:
        _, on_error = self._pop(tid)
        if on_error:
            on_error(exc)

    def shutdown(self, timeout_ms: int = 5000) -> None:
        self.thread.quit()
        self.thread.wait(timeout_ms)


class CameraPreviewWorker(QThread):
    """カメラのライブプレビュー（app.live.LivePreview を別スレッドで回す）。

    stop() で止める（requestInterruption）。終わると QThread.finished が出る。その時点でカメラは解放済み。
    """

    frame_ready = pyqtSignal(object, object)    # 表示用の画像（BGR）、LiveInfo
    failed = pyqtSignal(object)                 # 例外

    def __init__(self, preview, parent: QObject | None = None):
        super().__init__(parent)
        self.setObjectName("obs-autocrop-camera")
        self.preview = preview

    def run(self) -> None:
        try:
            self.preview.run(self.isInterruptionRequested, self.frame_ready.emit)
        except BaseException as e:      # noqa: BLE001  UI に渡して表示する
            self.failed.emit(e)

    def stop(self) -> None:
        self.requestInterruption()


class ObsPreviewWorker(QThread):
    """OBS の出力（フィルタ適用後のソース）を GetSourceScreenshot（JPEG、縮小）で fps ごとに取る。

    open_ws() は別の websocket 接続を返す（作業スレッドの接続と同時に使わないため）。止めると接続を切る。
    OBS が終了するなどで失敗したら failed を出して終わる。
    """

    frame_ready = pyqtSignal(object)            # BGR
    failed = pyqtSignal(object)

    def __init__(self, open_ws: Callable, source: str, *, fps: float = 3.0, width: int = 960,
                 parent: QObject | None = None):
        super().__init__(parent)
        self.setObjectName("obs-autocrop-obs-preview")
        self.open_ws, self.source, self.fps, self.width = open_ws, source, fps, width

    def run(self) -> None:
        ws = None
        try:
            ws = self.open_ws()
            interval = 1.0 / self.fps
            while not self.isInterruptionRequested():
                t0 = time.monotonic()
                data = ws.screenshot(self.source, width=self.width, fmt="jpg")
                img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    self.frame_ready.emit(img)
                rest = interval - (time.monotonic() - t0)
                while rest > 0 and not self.isInterruptionRequested():
                    self.msleep(int(min(rest, 0.05) * 1000) or 1)
                    rest = interval - (time.monotonic() - t0)
        except BaseException as e:      # noqa: BLE001
            if not self.isInterruptionRequested():
                self.failed.emit(e)
        finally:
            if ws is not None:
                try:
                    ws.disconnect()
                except Exception:       # noqa: BLE001  終了済みの OBS など
                    pass

    def stop(self) -> None:
        self.requestInterruption()
