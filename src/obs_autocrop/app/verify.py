"""補正後の確認（docs/DESIGN_phase2.md 3.4、6.1）。

OBS の出力（Crop/Pad を一時的に外した原寸）でマーカーを再検出し、期待する四隅と比べる。
四隅のずれを「一様な拡大縮小と平行移動（相似変換、回転なし）」と「残差」に分けて判定する:

    OK         そのまま一致（すべての角のずれ ≤ tol）
    OK_SCALED  形は一致（残差 ≤ residual_tol、倍率差 ≤ scale_tol、平行移動 ≤ shift_tol）。オートフォーカスなどによる
    NG         それ以外

実機（2026-11-23）: オートフォーカスでは倍率が変わるだけでなくレンズ歪みもわずかに変わり、倍率を除いた残差が
1.3〜1.6px 残った（中心から遠い角ほど大きい）。そのため OK_SCALED の残差は tol と別に residual_tol（既定 2px）とする。
平行移動の許容 shift_tol は residual_tol + |倍率差| × フレームの対角線の半分（ズームの中心は光軸で、四隅の中心と
一致しないため、倍率差に比例した見かけの平行移動が出る）。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from pathlib import Path

import cv2
import numpy as np

from obs_autocrop.app.errors import AppError, ExitCode
from obs_autocrop.app.session import ObsSession
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import MeasurementRecord, StateStore
from obs_autocrop.vision import detect as vdet
from obs_autocrop.vision.homography import marker_ratio, rect_corners_edge, to_edge
from obs_autocrop.vision.markers import POSITIONS

PAD_PX = 64  # 再検出で足す白い余白（P3）


class OutputActive(AppError):
    """配信中・録画中のため実行しない（出力に映る操作）。"""
    exit_code = ExitCode.OBS_STATE


# ---------------------------------------------------------------- 判定

@dataclass
class Judgement:
    verdict: str                  # "OK" | "OK_SCALED" | "NG"
    max_err: float                # 期待との差の最大（px、x・y の成分の最大）
    scale: float                  # 一様な倍率（1 なら倍率差なし）
    shift: tuple[float, float]    # 平行移動（px）
    residual: float               # 相似変換を除いた残差の最大（px）
    errors: list                  # 角ごとの差 [[dx, dy] × 4]（左上・右上・右下・左下）

    @property
    def ok(self) -> bool:
        return self.verdict != "NG"


def judge(expected, detected, tol: float = 1.0, scale_tol: float = 0.005, residual_tol: float = 2.0,
          frame_size: tuple[int, int] | None = None) -> Judgement:
    """期待する四隅 E と検出した四隅 D（どちらも 4×2、同じ順序）を比べる（設計書 6.1）。

    D ≈ s · (E − c) + c + t を最小二乗で解く（c は E の重心）。frame_size は平行移動の許容の計算に使う
    （省略時は四隅の外接矩形）。
    """
    e_abs = np.asarray(expected, float).reshape(4, 2)
    d_abs = np.asarray(detected, float).reshape(4, 2)
    c = e_abs.mean(axis=0)
    e, d = e_abs - c, d_abs - c
    t = d.mean(axis=0)                                   # e の平均は 0
    s = float((e * (d - t)).sum() / (e * e).sum())
    resid = d - (s * e + t)
    err = d_abs - e_abs
    max_err = float(np.abs(err).max())
    residual = float(np.abs(resid).max())
    if frame_size is None:
        frame_size = tuple(e_abs.max(axis=0) - e_abs.min(axis=0))
    shift_tol = residual_tol + abs(s - 1) * float(np.hypot(*frame_size)) / 2
    if max_err <= tol:
        verdict = "OK"
    elif residual <= residual_tol and abs(s - 1) <= scale_tol and float(np.abs(t).max()) <= shift_tol:
        verdict = "OK_SCALED"
    else:
        verdict = "NG"
    return Judgement(verdict, round(max_err, 3), s, (round(float(t[0]), 3), round(float(t[1]), 3)),
                     round(residual, 3), np.round(err, 3).tolist())


def redetect(frame: np.ndarray, detector, ids) -> tuple[vdet.Measurement, dict]:
    """1 枚の画像でマーカーを検出する（端に接するマーカーのため白で余白を足す）。"""
    m, dets = vdet.measure([frame], detector, tuple(ids), min_valid=1, pad_px=PAD_PX)
    return m, dets[0]


def quad_of(m: vdet.Measurement) -> np.ndarray:
    """外側の四隅（画素中心の座標、左上・右上・右下・左下）。"""
    return np.array([m.corners[m.positions[p]] for p in POSITIONS], float)


def shape_metrics(m: vdet.Measurement, det: dict, ids) -> dict:
    """補正後の形の指標: 各マーカーの縦横比（1 が正方形）と、四隅の縦横比（高さ / 幅）。"""
    ratios = [round(marker_ratio(to_edge(det[i][0])), 4) for i in ids if len(det.get(i, [])) == 1]
    e = to_edge(quad_of(m))
    top, bottom = np.linalg.norm(e[1] - e[0]), np.linalg.norm(e[2] - e[3])
    left, right = np.linalg.norm(e[3] - e[0]), np.linalg.norm(e[2] - e[1])
    return {"marker_ratio": ratios,
            "marker_ratio_dev_max": round(max(abs(r - 1) for r in ratios), 4) if ratios else None,
            "quad_aspect": round(float(((left + right) / 2) / ((top + bottom) / 2)), 5)}


def expected_corners(rec: MeasurementRecord, mode: CropMode) -> np.ndarray:
    """期待する外側の四隅（画素中心の座標）。台形補正は R の四隅、補正なしは計測時の四隅。"""
    if mode == CropMode.PERSPECTIVE:
        rec.crop_for(mode)                              # 台形補正の結果がなければ StoreError
        from obs_autocrop.app.corners import expected_after_edit, is_edited
        if is_edited(rec):                              # 台形補正の手動調整（Phase 3、決定 2）
            return expected_after_edit(rec)
        return rect_corners_edge(rec.measured_rect) - 0.5   # 微調整（2-5）しても期待は計測した R
    corners = rec.markers["corners"]
    return np.array([corners[str(rec.markers["positions"][p])] for p in POSITIONS], float)


# ---------------------------------------------------------------- サービス

@dataclass
class VerifyResult:
    mode: str
    judgement: Judgement
    shape: dict
    image: str | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.judgement.ok

    def to_dict(self) -> dict:
        return {**asdict(self), "ok": self.ok}


class Verifier:
    def __init__(self, cfg: AppConfig, session: ObsSession, store: StateStore):
        self.cfg, self.session, self.store = cfg, session, store

    def verify(self, rec: MeasurementRecord, mode: CropMode, tol: float | None = None,
               scale_tol: float | None = None, residual_tol: float | None = None) -> VerifyResult:
        if self.session.output_active():
            raise OutputActive("配信中または録画中です。verify は Crop/Pad を一時的に外すため、停止中に実行してください")
        warnings = []
        if mode == CropMode.PERSPECTIVE:
            st = self.session.perspective.status()
            if not st.enabled or st.matrix is None or not np.allclose(st.matrix, rec.perspective_matrix, atol=1e-9):
                warnings.append("射影補正の行列が計測結果と違うか、無効です（apply を実行しましたか）")
        frame = self.session.capture_full()
        ids = self.cfg.markers.ids
        det = vdet.make_detector(self.cfg.markers.dictionary, self.cfg.measure.adaptive_win_max,
                                 self.cfg.measure.adaptive_win_step)
        m, d = redetect(frame, det, ids)
        v = self.cfg.verify
        j = judge(expected_corners(rec, mode), quad_of(m), tol if tol is not None else v.tol,
                  scale_tol if scale_tol is not None else v.scale_tol,
                  residual_tol if residual_tol is not None else v.residual_tol, rec.frame_size)
        shape = shape_metrics(m, d, ids)
        if mode == CropMode.PERSPECTIVE and rec.perspective:
            shape["aspect_vs_record"] = round(shape["quad_aspect"] / rec.perspective["aspect"] - 1, 5)
        if mode == CropMode.PERSPECTIVE and rec.perspective and rec.perspective.get("rect_measured"):
            warnings.append("クロップは微調整されています（確認は計測した R に対して行います）")
        if mode == CropMode.PERSPECTIVE and rec.perspective and rec.perspective.get("quad_measured"):
            warnings.append("台形補正を手動調整しています（確認は調整後の行列で、マーカーが写るべき位置と比べます）")
        img_dir = self.store.root / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        path = img_dir / f"{dt.datetime.now():%Y%m%d-%H%M%S}-verify.jpg"
        cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
        res = VerifyResult(mode.value, j, shape, str(path), warnings)
        self.store.log({"cmd": "verify", **res.to_dict()})
        return res
