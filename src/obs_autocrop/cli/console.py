"""端末での表示と確認（Interaction の CLI 実装、docs/DESIGN_phase2.md 3.6）。"""

from __future__ import annotations

import select
import sys
import time
from collections.abc import Callable
from typing import TextIO


class ConsoleInteraction:
    def __init__(self, yes: bool = False, out: TextIO | None = None, err: TextIO | None = None,
                 inp: TextIO | None = None, poll_s: float = 0.5):
        self.yes = yes
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.inp = inp or sys.stdin
        self.poll_s = poll_s

    def info(self, msg: str) -> None:
        print(msg, file=self.out)

    def warn(self, msg: str) -> None:
        print(f"WARN: {msg}", file=self.err)

    def step(self, n: int, total: int, title: str) -> None:
        print(f"\n[{n}/{total}] {title}", file=self.out)

    def confirm(self, question: str, default: bool = False, kind: str = "") -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        if self.yes:
            print(f"{question} {hint} y（--yes）", file=self.out)
            return True
        if not self.inp.isatty():
            print(f"{question} {hint} {'y' if default else 'n'}（対話できないため既定値。--yes で実行）", file=self.out)
            return default
        try:
            ans = input(f"{question} {hint} ").strip().lower()
        except EOFError:
            return default
        return default if not ans else ans in ("y", "yes")

    def interactive(self) -> bool:
        return self.inp.isatty()

    def prompt(self, text: str) -> str | None:
        try:
            if self.inp is sys.stdin:
                return input(text)
            print(text, end="", file=self.out)
            line = self.inp.readline()
            return line.rstrip("\n") if line else None
        except EOFError:
            return None

    def wait_for(self, message: str, check: Callable[[], bool], timeout: float) -> bool:
        """check が真になるまで待つ。Enter が押されたらその時点で check を確かめる。"""
        print(f"{message}（待機中。最大 {timeout:.0f} 秒）", file=self.out)
        deadline = time.monotonic() + timeout
        interactive = self.inp.isatty()
        while True:
            if check():
                return True
            if time.monotonic() >= deadline:
                return False
            if interactive:
                r, _, _ = select.select([self.inp], [], [], self.poll_s)
                if r:
                    self.inp.readline()
            else:
                time.sleep(self.poll_s)
