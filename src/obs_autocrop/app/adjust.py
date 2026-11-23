"""微調整モード（docs/DESIGN_phase2.md 3.4、PLAN.md 8章）。

クロップ（補正なしは外接矩形、台形補正は R）を 1 行ずつのコマンドで変え、そのたびに OBS へ適用して自動配置も
やり直す。四隅の手動微調整（射影の行列を変える）は Phase 3 の GUI で行う。

コマンド:
    x+2  y-1  w+10  h-4      各値を増減する（+ と - の後は整数）
    x=100                    1 つの値を指定する
    set X Y W H              4 つの値をまとめて指定する
    show                     現在値を表示する
    reset                    計測値に戻す
    save                     現在値を計測結果として保存する（apply --from-last で再適用できる）
    help / ?                 使い方
    q / quit / exit          終了する
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from obs_autocrop.app.session import LayoutResult, ObsSession, crop_from_filter
from obs_autocrop.app.settings import CropMode
from obs_autocrop.app.store import MeasurementRecord, StateStore
from obs_autocrop.models import CropRect

HELP = """コマンド: x+2 y-1 w+10 h-4（増減） / x=100（指定） / set X Y W H / show / reset（計測値に戻す）
          / save（計測結果として保存） / q（終了）"""

_DELTA = re.compile(r"^([xywh])\s*([+-])\s*(\d+)$")
_ASSIGN = re.compile(r"^([xywh])\s*=\s*(-?\d+)$")


class CommandError(ValueError):
    pass


@dataclass(frozen=True)
class Command:
    kind: str                       # "delta" | "assign" | "set" | "show" | "reset" | "save" | "help" | "quit" | "noop"
    field: str = ""
    value: int = 0
    values: tuple[int, ...] = ()


def parse_command(line: str) -> Command:
    s = line.strip().lower()
    if not s:
        return Command("noop")
    if s in ("q", "quit", "exit"):
        return Command("quit")
    if s in ("show", "reset", "save"):
        return Command(s)
    if s in ("help", "?", "h?"):
        return Command("help")
    m = _DELTA.match(s)
    if m:
        return Command("delta", m.group(1), int(m.group(3)) * (1 if m.group(2) == "+" else -1))
    m = _ASSIGN.match(s)
    if m:
        return Command("assign", m.group(1), int(m.group(2)))
    parts = s.split()
    if parts[0] == "set":
        if len(parts) != 5 or not all(re.fullmatch(r"-?\d+", p) for p in parts[1:]):
            raise CommandError("set には 4 つの整数を指定してください（set X Y W H）")
        return Command("set", values=tuple(int(p) for p in parts[1:]))
    raise CommandError(f"わからないコマンドです: {line.strip()!r}（help で使い方）")


def apply_command(rect: CropRect, cmd: Command) -> CropRect:
    """矩形にコマンドを適用した新しい矩形（範囲の確認はしない）。"""
    if cmd.kind == "delta":
        return CropRect(**{**vars(rect), cmd.field: getattr(rect, cmd.field) + cmd.value})
    if cmd.kind == "assign":
        return CropRect(**{**vars(rect), cmd.field: cmd.value})
    if cmd.kind == "set":
        return CropRect(*cmd.values)
    return rect


@dataclass
class AdjustState:
    rect: CropRect
    size: tuple[int, int] | None = None
    layout: LayoutResult | None = None
    warnings: tuple[str, ...] = ()


class AdjustSession:
    def __init__(self, session: ObsSession, rec: MeasurementRecord, mode: CropMode, store: StateStore, *,
                 layout: bool = True, anchor: str | None = None):
        self.session, self.rec, self.mode, self.store = session, rec, mode, store
        self.do_layout, self.anchor = layout, anchor
        self.base = rec.crop_for(mode)                  # reset で戻す値
        self.frame_size = rec.frame_size
        self.rect = self.current_obs_crop() or self.base
        self.changed = False
        self.saved_path = None

    def current_obs_crop(self) -> CropRect | None:
        f = self.session.ws.get_filter(self.session.source, self.session.crop_name)
        if not f.enabled:
            return None
        return crop_from_filter(f.settings, self.session.ws.get_source_size(self.session.source))

    def set_rect(self, rect: CropRect) -> AdjustState:
        """フレームの範囲に収めて OBS に適用し、配置もやり直す。"""
        clamped, warnings = rect.clamp(*self.frame_size)
        size = self.session.set_crop(clamped)
        lo = self.session.layout(self.anchor, transition=False) if self.do_layout else None
        self.rect, self.changed = clamped, True
        return AdjustState(clamped, size, lo, tuple(warnings))

    def handle(self, cmd: Command) -> AdjustState | None:
        """コマンドを実行する。quit なら None。"""
        if cmd.kind == "quit":
            return None
        if cmd.kind in ("delta", "assign", "set"):
            return self.set_rect(apply_command(self.rect, cmd))
        if cmd.kind == "reset":
            return self.set_rect(self.base)
        if cmd.kind == "save":
            new = self.rec.with_crop(self.mode, self.rect)
            self.saved_path = self.store.save_measurement(new)
            self.rec = self.store.load_measurement(self.saved_path)
            self.store.log({"cmd": "adjust-save", "mode": self.mode.value, "rect": vars(self.rect),
                            "history": str(self.saved_path)})
        return AdjustState(self.rect)
