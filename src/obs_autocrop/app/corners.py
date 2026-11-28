"""台形補正の手動調整（四隅の編集）の計算（docs/DESIGN_phase3.md 5.1）。Qt に依存しない。

- recompute: 編集した外側の四隅から R と行列を計算し直した計測結果を作る。縦横比は計測時の値を使う
  （マーカーからの推定はやり直さない）。編集前の四隅（マーカーの実際の位置）は perspective.quad_measured に残す。
- expected_after_edit: verify の期待値（決定 2）。計測した四隅 Q を、編集後の行列の逆（入力 → 出力）で写した位置。
  編集していなければ R の四隅と一致する。

座標は画素中心の座標（vision/homography.py と同じ規約）。
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from obs_autocrop.app.store import MeasurementRecord, StoreError, now_iso
from obs_autocrop.vision.homography import apply, normalize, solve, to_edge


def _require(rec: MeasurementRecord) -> dict:
    if not rec.perspective:
        raise StoreError("この計測結果には台形補正の結果がありません")
    return rec.perspective


def is_edited(rec: MeasurementRecord) -> bool:
    return bool(rec.perspective and rec.perspective.get("quad_measured"))


def current_quad(rec: MeasurementRecord) -> list[tuple[float, float]]:
    """いま使っている外側の四隅（編集していれば編集後）。"""
    return [tuple(p) for p in _require(rec)["quad"]]


def measured_quad(rec: MeasurementRecord) -> list[tuple[float, float]]:
    """計測した外側の四隅（マーカーの実際の位置）。編集しても変わらない。"""
    p = _require(rec)
    return [tuple(q) for q in (p.get("quad_measured") or p["quad"])]


def recompute(rec: MeasurementRecord, quad_px, *, max_skew_warn_deg: float = 25.0,
              label: str | None = None) -> MeasurementRecord:
    """編集した四隅（画素中心の座標、左上・右上・右下・左下）から R と行列を計算し直す。

    クロップの微調整（rect_measured）は R が変わるため取り消す。
    """
    p = _require(rec)
    w, h = rec.frame_size
    aspect = float(p["aspect"])
    res = solve(quad_px, w, h, target_mm=(1.0, aspect), aspect_source="target_mm",
                max_skew_warn_deg=max_skew_warn_deg)
    new = res.to_dict()
    new["aspect_source"] = p.get("aspect_source", "markers")     # 縦横比の決め方は計測時のまま
    new["estimate"] = p.get("estimate")
    new["quad_measured"] = [list(q) for q in measured_quad(rec)]
    return replace(rec, perspective=new, timestamp=now_iso(),
                   label=label if label is not None else (rec.label.replace("+corners", "") + "+corners"),
                   warnings=list(rec.warnings))


def reset(rec: MeasurementRecord) -> MeasurementRecord:
    """計測した四隅に戻す（手動調整の取り消し）。"""
    if not is_edited(rec):
        return rec
    back = recompute(rec, measured_quad(rec), label=rec.label.replace("+corners", ""))
    p = dict(back.perspective)
    p.pop("quad_measured", None)          # 計測した四隅そのものなので「編集済み」ではない
    return replace(back, perspective=p)


def expected_after_edit(rec: MeasurementRecord) -> np.ndarray:
    """verify の期待値: 計測した四隅を、いまの行列（出力 → 入力）の逆で補正後の画像に写した位置（画素中心）。"""
    p = _require(rec)
    w, h = rec.frame_size
    m = np.array(p["matrix"], float)
    q = normalize(to_edge(measured_quad(rec)), w, h)
    out = apply(np.linalg.inv(m), q) * (w, h)
    return out - 0.5
