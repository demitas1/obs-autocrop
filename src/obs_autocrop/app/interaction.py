"""表示と確認の抽象（docs/DESIGN_phase2.md 3.6）。

アプリ層は print / input を直接使わず、Interaction を通す。CLI は ConsoleInteraction（cli/console.py）、
テストは AutoInteraction、Phase 3 の GUI はダイアログで実装する。
実環境に影響する操作（クロップの一時無効化、トランジション、シーンファイルの書き込み、フィルタの追加）の
前は必ず confirm を通す。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol


class Interaction(Protocol):
    def info(self, msg: str) -> None:
        ...

    def warn(self, msg: str) -> None:
        ...

    def step(self, n: int, total: int, title: str) -> None:
        """統合フローの進行（n / total）。"""
        ...

    def confirm(self, question: str, default: bool = False) -> bool:
        ...

    def wait_for(self, message: str, check: Callable[[], bool], timeout: float) -> bool:
        """ユーザーの操作（OBS の起動など）を待つ。check が真になれば True、時間切れや中止なら False。"""
        ...


@dataclass
class AutoInteraction:
    """テスト用。confirm にはあらかじめ決めた答えを順に返し（尽きたら default_answer）、表示を記録する。"""

    answers: list[bool] = field(default_factory=list)
    default_answer: bool = True
    poll_s: float = 0.0
    log: list[tuple[str, str]] = field(default_factory=list)

    def info(self, msg: str) -> None:
        self.log.append(("info", msg))

    def warn(self, msg: str) -> None:
        self.log.append(("warn", msg))

    def step(self, n: int, total: int, title: str) -> None:
        self.log.append(("step", f"{n}/{total} {title}"))

    def confirm(self, question: str, default: bool = False) -> bool:
        ans = self.answers.pop(0) if self.answers else self.default_answer
        self.log.append(("confirm", f"{question} -> {ans}"))
        return ans

    def wait_for(self, message: str, check: Callable[[], bool], timeout: float) -> bool:
        self.log.append(("wait", message))
        deadline = time.monotonic() + timeout
        while True:
            if check():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self.poll_s)

    def messages(self, kind: str) -> list[str]:
        return [m for k, m in self.log if k == kind]
