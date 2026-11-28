"""Interaction の GUI 版（docs/DESIGN_phase3.md 5.2、1章の決定 3）。

作業スレッドから呼ばれる。表示はシグナルで UI スレッドへ、確認は UI スレッドでダイアログを出して答えを待つ
（BlockingQueuedConnection）。確認は種類（kind）ごとに「このセッションでは確認しない」で省略できる。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from PyQt6.QtCore import QObject, Qt, QThread, pyqtSignal

from obs_autocrop.gui import dialogs

TITLES = {**dialogs.CONFIRM_KINDS, "": "確認"}


class GuiInteraction(QObject):
    logged = pyqtSignal(str, str)       # メッセージ, level（info / warn / error / ok）
    stepped = pyqtSignal(str)           # 進行の表示（ステータスバー）
    _ask = pyqtSignal(object)           # UI スレッドで確認する（BlockingQueuedConnection）

    def __init__(self, parent_widget, policy: dialogs.ConfirmPolicy | None = None):
        super().__init__()
        self.parent_widget = parent_widget
        self.policy = policy or dialogs.ConfirmPolicy()
        self.cancel = threading.Event()     # wait_for の中止（UI から set する）
        self._ask.connect(self._on_ask, Qt.ConnectionType.BlockingQueuedConnection)

    # ------------------------------------------------------------ Interaction

    def info(self, msg: str) -> None:
        self.logged.emit(msg, "info")

    def warn(self, msg: str) -> None:
        self.logged.emit(msg, "warn")

    def step(self, n: int, total: int, title: str) -> None:
        self.stepped.emit(f"[{n}/{total}] {title}")
        self.logged.emit(f"[{n}/{total}] {title}", "info")

    def confirm(self, question: str, default: bool = False, kind: str = "") -> bool:
        req = {"question": question, "default": default, "kind": kind, "answer": default}
        if QThread.currentThread() is self.thread():
            self._on_ask(req)                # UI スレッドから呼ばれた（ブロッキング接続はデッドロックする）
        else:
            self._ask.emit(req)
        return bool(req["answer"])

    def wait_for(self, message: str, check: Callable[[], bool], timeout: float) -> bool:
        """作業スレッドで待つ。UI からは cancel.set() で中止できる。"""
        self.cancel.clear()
        self.logged.emit(message, "warn")
        self.stepped.emit(message)
        deadline = time.monotonic() + timeout
        while not self.cancel.is_set():
            if check():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)
        return False

    def prompt(self, text: str) -> str | None:
        return None          # GUI の微調整はスピンボックスで行う

    def interactive(self) -> bool:
        return False

    # ------------------------------------------------------------ UI スレッド

    def _on_ask(self, req: dict) -> None:
        kind = req["kind"]
        if kind and not self.policy.should_ask(kind):
            req["answer"] = True
            self.logged.emit(f"（確認を省略）{req['question']}", "info")
            return
        ok_text = "はい" if req["question"].rstrip().endswith(("か", "か？", "?")) else "実行"
        req["answer"] = dialogs.ask(self.parent_widget, self.policy, kind or "other", TITLES.get(kind, "確認"),
                                    req["question"], ok_text=ok_text, allow_skip=bool(kind))
