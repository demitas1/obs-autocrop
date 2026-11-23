"""結果の表示用の整形（文字列を返すだけ。出力は呼び出し側）。"""

from __future__ import annotations

from obs_autocrop.app.session import ObsStatus
from obs_autocrop.models import CropRect
from obs_autocrop.obsctl.layout import Box


def rect(r: CropRect | None) -> str:
    return "—" if r is None else f"x={r.x} y={r.y} w={r.w} h={r.h}"


def box(b: Box | None) -> str:
    return "—" if b is None else f"({b.x0:.0f}, {b.y0:.0f})–({b.x1:.0f}, {b.y1:.0f}) [{b.w:.0f}×{b.h:.0f}]"


def yesno(v: bool | None) -> str:
    return {True: "はい", False: "いいえ", None: "—"}[v]


def table(rows: list[list[str]], header: list[str] | None = None, indent: str = "  ") -> str:
    data = ([header] if header else []) + rows
    if not data:
        return ""
    widths = [max(_w(r[i]) for r in data if i < len(r)) for i in range(max(len(r) for r in data))]
    lines = []
    for n, r in enumerate(data):
        cells = [c + " " * (widths[i] - _w(c)) for i, c in enumerate(r)]
        lines.append(indent + "  ".join(cells).rstrip())
        if header and n == 0:
            lines.append(indent + "  ".join("-" * w for w in widths))
    return "\n".join(lines)


def _w(s: str) -> int:
    """表示幅（全角は 2）。"""
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in str(s))


def status(st: ObsStatus, mode: str, anchor: str) -> str:
    out = [f"OBS {st.obs_version}（obs-websocket {st.websocket_version}）  キャンバス {st.canvas[0]}×{st.canvas[1]}"
           f"  Studio モード: {yesno(st.studio_mode)}  録画: {yesno(st.recording)}  配信: {yesno(st.streaming)}",
           f"対象ソース: {st.source!r}  サイズ（フィルタ適用後）{st.source_size[0]}×{st.source_size[1]}",
           f"モード（config.toml）: {mode}", "", "フィルタ:"]
    out.append(table([[str(f.index), f.name, f.kind, "有効" if f.enabled else "無効"] for f in st.filters]))
    out.append(f"  順序のチェック: {'OK' if not st.order_problems else 'NG ' + '; '.join(st.order_problems)}")
    if st.perspective is not None:
        p = st.perspective
        out.append(f"  射影補正: {'有効' if p.enabled else '無効'}  シェーダー {p.version}（リポジトリ {p.expected_version}）"
                   f"  行列: {'単位行列（素通し）' if st.perspective_identity else '補正中'}"
                   + (f"  エラー: {p.last_error.strip()}" if p.last_error else ""))
    out.append(f"  クロップ: {rect(st.crop)}{'' if st.crop_enabled in (True, None) else '（Crop/Pad は無効）'}")
    out += ["", "シーンアイテム:",
            f"  表示範囲: {box(st.item_box)}" + (f"（{st.item_note}）" if st.item_note else ""),
            f"  [layout] anchor = {anchor} の配置: {box(st.layout_box)}"
            + {True: "  → 一致", False: "  → 違う（layout で合わせられる）", None: ""}[st.layout_matches]]
    for n in st.notes:
        out.append(f"\nNOTE: {n}")
    return "\n".join(out)
