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


def measurement(res) -> str:
    """MeasureResult の表示。"""
    r = res.record
    m = r.markers
    out = [f"計測 {r.timestamp}  カメラ {r.camera['node']}  {r.format['width']}×{r.format['height']} "
           f"{r.format['fourcc']}  有効フレーム {m['frames_valid']}/{m['frames_total']}",
           "外側の四隅（画素中心）: " + ", ".join(
               f"{pos}=({m['corners'][str(i)][0]:.1f}, {m['corners'][str(i)][1]:.1f})" for pos, i in m["positions"].items()),
           f"補正なし（外接矩形）: {rect(r.bbox)}"]
    if res.repeatability:
        rp = res.repeatability
        out.append("ばらつき: " + "  ".join(f"{k} {rp[k]['min']}〜{rp[k]['max']}" for k in ("x", "y", "w", "h"))
                   + f"  → {'±1px 以内' if rp['within_1px'] else '±1px を超えた'}")
    p = r.perspective
    if p:
        est = p.get("estimate") or {}
        out.append(f"台形補正: R {rect(r.perspective_rect)}  縦横比 {p['aspect']:.5f}（{p['aspect_source']}"
                   + (f"、推定の残差 最大 {est['residual_max']:.2%}" if est else "") + "）"
                   + f"  傾き 最大 {max(p['skew_deg']):.1f}°")
        if r.prediction:
            pr = r.prediction
            out.append("  予測（補正後に再検出）: " + (pr["error"] if "error" in pr else
                       f"四隅のずれ 最大 {pr['max_err']}px（{pr['verdict']}）  マーカーの縦横比の偏り 最大 "
                       f"{pr['marker_ratio_dev_max']:.2%}"))
    else:
        out.append("台形補正: 計算できませんでした")
    for w in r.warnings:
        out.append(f"WARN: {w}")
    out.append(f"保存: {res.path}")
    for k, v in res.images.items():
        out.append(f"画像（{k}）: {v}")
    return "\n".join(out)


def apply_result(res) -> str:
    out = [f"適用（{res.mode}）: クロップ {rect(res.crop)} → ソースサイズ {res.size[0]}×{res.size[1]} "
           f"{'OK' if res.size_ok else 'NG'}"]
    if res.layout:
        lo = res.layout
        out.append(f"配置: {box(lo.box)}"
                   + ("" if not lo.studio_mode else
                      ("（トランジション済み）" if lo.transitioned else "（Studio モード: プレビューのみ。プログラムへはトランジション）")))
    for w in res.warnings:
        out.append(f"WARN: {w}")
    out.append(f"適用前の状態: {res.snapshot}（obs-autocrop restore {res.snapshot} で戻せます）")
    return "\n".join(out)


def verify_result(res) -> str:
    j = res.judgement
    msg = {"OK": "OK（四隅が一致）",
           "OK_SCALED": f"OK（形は一致。倍率差 {j.scale - 1:+.2%}。オートフォーカスなどによる）",
           "NG": "NG（四隅がずれています。計測し直すか、設置を確認してください）"}[j.verdict]
    out = [f"確認（{res.mode}）: {msg}",
           f"  四隅のずれ 最大 {j.max_err}px  倍率 {j.scale:.5f}  平行移動 ({j.shift[0]:+.2f}, {j.shift[1]:+.2f})px"
           f"  残差 最大 {j.residual}px",
           "  角ごとのずれ（左上・右上・右下・左下）: " + "  ".join(f"({dx:+.1f}, {dy:+.1f})" for dx, dy in j.errors)]
    s = res.shape
    if s.get("marker_ratio"):
        out.append(f"  マーカーの縦横比 {s['marker_ratio']}（1 からの偏り 最大 {s['marker_ratio_dev_max']:.2%}）")
    if "aspect_vs_record" in s:
        out.append(f"  四隅の縦横比 {s['quad_aspect']:.5f}（計測時の値との差 {s['aspect_vs_record']:+.3%}）")
    for w in res.warnings:
        out.append(f"WARN: {w}")
    if res.image:
        out.append(f"  画像: {res.image}")
    return "\n".join(out)
