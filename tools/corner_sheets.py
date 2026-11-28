"""四隅にマーカーを置いた印刷用 PDF（範囲の角 = マーカーの黒枠の外側の角）。

対象の範囲（A4・B4 の横向きなど）より大きな用紙（既定 A3 横）の中央に範囲を置き、四隅にマーカーを配置する。
マーカーの白い余白は範囲の外にはみ出すため、範囲と同じ大きさの用紙には印刷できない。

    .venv/bin/python tools/corner_sheets.py                      # A4 横・B4 横（JIS）を A3 横に、30mm、300dpi
    .venv/bin/python tools/corner_sheets.py --area A4 --page A3 --size-mm 25 --out DIR

既定の出力先は ~/.local/state/obs-autocrop/markers/。辞書・ID・余白のセル数は config.toml の [markers]（なければ既定値）。
"""

from __future__ import annotations

import argparse
from pathlib import Path

from obs_autocrop.app.settings import AppConfig, MarkersConfig
from obs_autocrop.config import DEFAULT_CONFIG_PATH
from obs_autocrop.platforms.linux.app_paths import LinuxAppPaths
from obs_autocrop.vision import markers as vmk


def landscape(name: str) -> tuple[float, float]:
    w, h = vmk.PAPER_MM[name]
    return max(w, h), min(w, h)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--area", action="append", choices=sorted(vmk.PAPER_MM), help="範囲（横向き）。複数可。既定 A4 と B4")
    ap.add_argument("--page", default="A3", choices=sorted(vmk.PAPER_MM), help="用紙（横向き）。既定 A3")
    ap.add_argument("--size-mm", type=float, default=30, help="マーカーの黒枠の 1 辺（既定 30）")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--out", type=Path, help="出力先（既定 ~/.local/state/obs-autocrop/markers/）")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = ap.parse_args()

    mc = AppConfig.load(args.config).markers if args.config.exists() else MarkersConfig()
    dictionary = vmk.get_dictionary(mc.dictionary)
    spec = vmk.make_spec(dictionary, args.size_mm, mc.quiet_zone_cells, args.dpi)
    out = args.out or LinuxAppPaths().state_dir() / "markers"
    out.mkdir(parents=True, exist_ok=True)
    page_mm = landscape(args.page)
    for area_name in args.area or ["A4", "B4"]:
        area_mm = landscape(area_name)
        title = f"{area_name} landscape area {area_mm[0]:g} x {area_mm[1]:g} mm" + (" (JIS B)" if area_name.startswith("B") else "")
        page = vmk.render_corner_sheet(dictionary, list(mc.ids), spec, area_mm, page_mm, title=title)
        path = out / f"aruco-corners-{area_name}-landscape-on-{args.page}-{spec.actual_mm:.1f}mm.pdf"
        page.save(path, resolution=spec.dpi)
        print(f"{path}  範囲 {area_mm[0]:g}×{area_mm[1]:g}mm、用紙 {args.page} 横 {page_mm[0]:g}×{page_mm[1]:g}mm、"
              f"マーカー {spec.actual_mm:.2f}mm（要求 {args.size_mm:g}mm）")
    print("等倍（100%、ページに合わせない）で印刷し、縦横のスケール（100mm）を定規で確認してください")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
