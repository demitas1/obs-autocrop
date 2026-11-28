"""マーカーの生成（CLI の markers generate と GUI のメニューで共通）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from obs_autocrop.app.settings import MarkersConfig
from obs_autocrop.vision import markers as vmk

PRINT_NOTE = "等倍（100%、ページに合わせない）で印刷し、ページ下の 50mm のスケールを定規で確認してください"


@dataclass
class MarkersResult:
    spec: vmk.MarkerSpec
    files: dict[str, Path]

    def lines(self) -> list[str]:
        s = self.spec
        out = [f"マーカー: 1 辺 {s.actual_mm:.2f}mm（要求 {s.size_mm}mm、{s.dpi}dpi）、切り取り範囲 "
               f"{s.tile_px * 25.4 / s.dpi:.1f}mm"]
        out += [f"  {k}: {p}" for k, p in self.files.items()]
        return out


def generate(mc: MarkersConfig | None, size_mm: float, dpi: int, out_dir: Path) -> MarkersResult:
    mc = mc or MarkersConfig()
    dictionary = vmk.get_dictionary(mc.dictionary)
    spec = vmk.make_spec(dictionary, size_mm, mc.quiet_zone_cells, dpi)
    return MarkersResult(spec, vmk.save_markers(Path(out_dir), dictionary, list(mc.ids), spec))
