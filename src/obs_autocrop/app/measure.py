"""計測（docs/DESIGN_phase2.md 3.4。OBS の終了中に実行する）。

カメラを OpenCV で開いて計測し、外接矩形（補正なし）と射影補正の R・行列（台形補正）の両方を求めて保存する。
射影補正の計算に失敗しても外接矩形は保存する（perspective = None、警告）。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from obs_autocrop.app.settings import AppConfig
from obs_autocrop.app.store import MeasurementRecord, StateStore, now_iso
from obs_autocrop.app.verify import judge, quad_of, redetect, shape_metrics
from obs_autocrop.models import CameraSourceConfig, CropRect, ObsRunning
from obs_autocrop.obsctl.scene_file import SceneCollection
from obs_autocrop.vision import capture as vcap
from obs_autocrop.vision import detect as vdet
from obs_autocrop.vision.homography import (PerspectiveError, frames_from_detections, rect_corners_edge, solve,
                                            warp_like_shader)


@dataclass
class MeasureResult:
    record: MeasurementRecord
    path: Path                               # 履歴に保存したファイル
    images: dict[str, str] = field(default_factory=dict)
    repeatability: dict | None = None        # runs > 1 のとき、外接矩形のばらつき


def summarize_runs(crops: list[CropRect]) -> dict:
    """複数回の計測の外接矩形のばらつき（E4 と同じ。全計測が中央値から 1px 以内なら within_1px）。"""
    out = {}
    for k in ("x", "y", "w", "h"):
        vals = [getattr(c, k) for c in crops]
        out[k] = {"min": min(vals), "max": max(vals), "median": float(np.median(vals))}
    out["within_1px"] = all(abs(getattr(c, k) - out[k]["median"]) <= 1 for c in crops for k in ("x", "y", "w", "h"))
    return out


class Measurer:
    def __init__(self, cfg: AppConfig, platform, store: StateStore, ui):
        self.cfg, self.platform, self.store, self.ui = cfg, platform, store, ui

    def detector(self):
        return vdet.make_detector(self.cfg.markers.dictionary, self.cfg.measure.adaptive_win_max,
                                  self.cfg.measure.adaptive_win_step)

    def capture_format(self) -> tuple[vcap.CaptureFormat, list[str]]:
        """OBS のシーンファイルのソース設定を優先し、-1 の項目は [camera.format] で補う（PLAN.md 9.1）。"""
        default = self.cfg.camera.format.as_dict()
        try:
            path = self.platform.obs_paths.collection_path(self.cfg.obs.collection or None)
            sc = SceneCollection.load(path)
            src = sc.find_source(self.cfg.target.source_name, self.cfg.target.source_uuid or None)
            obs_cfg = sc.get_camera_config(src, self.platform.source_adapter)
        except (OSError, LookupError, ValueError) as e:
            fmt, _ = vcap.resolve_format(CameraSourceConfig(), default)
            return fmt, [f"シーンファイルからソースの設定を読めないため [camera.format] を使います（{e}）"]
        return vcap.resolve_format(obs_cfg, default)

    def apply_controls(self, node: str) -> list[str]:
        want = self.cfg.camera.controls_dict
        if not want:
            return []
        ctl = self.platform.camera_controls
        cur = ctl.get(node, list(want))
        diff = {k: v for k, v in want.items() if cur.get(k) != v}
        if diff:
            self.ui.info(f"カメラのコントロールを設定します: {diff}")
            ctl.set(node, {k: v for k, v in want.items()})   # 書いた順に（自動系を先に）
            cur = ctl.get(node, list(want))
        return [f"コントロール {k} が {cur.get(k)}（設定値 {v}）のままです" for k, v in want.items() if cur.get(k) != v]

    def _bbox_warnings(self, warnings: list[str], has_perspective: bool) -> list[str]:
        """外接矩形の「傾き」の警告は補正なしのときの注意。台形補正のモードでは想定どおりなので注記する。"""
        if self.cfg.mode.value == "perspective" and has_perspective:
            return [f"（補正なしの場合の注意。台形補正では問題なし）{w}" if w.startswith("傾き") else w for w in warnings]
        return list(warnings)

    def measure(self, runs: int = 1, label: str = "") -> MeasureResult:
        if self.platform.obs_process.is_running():
            raise ObsRunning("OBS が起動中です。カメラを開けないため、OBS を終了してから measure を実行してください")
        mc = self.cfg.measure
        resolved = self.platform.camera_locator.resolve(self.cfg.camera.identity)
        node = resolved.node
        fmt, warnings = self.capture_format()
        warnings += self.apply_controls(node)
        self.ui.info(f"カメラ {node}  {fmt}  計測 {runs} 回 × {mc.measure_frames} フレーム")
        det = self.detector()
        ids = self.cfg.markers.ids
        crops, last = [], None
        for i in range(runs):
            frames = vcap.capture(self.platform.capture_backend, node, fmt, n=mc.measure_frames,
                                  warmup=mc.warmup_frames)
            m, dets = vdet.measure(frames, det, ids, mc.min_valid, mc.margin_px, mc.skew_tol_ratio)
            crops.append(m.crop)
            last = (m, dets, frames)
            if runs > 1:
                self.ui.info(f"  [{i + 1}/{runs}] 外接矩形 x={m.crop.x} y={m.crop.y} w={m.crop.w} h={m.crop.h}")
        m, dets, frames = last
        repeat = summarize_runs(crops) if runs > 1 else None
        if repeat and not repeat["within_1px"]:
            warnings.append("計測のばらつきが ±1px を超えました（カメラ・マーカー・照明を確認してください）")

        persp = pred = None
        frame = frames[-1]
        try:
            p = self.cfg.perspective
            res = solve(quad_of(m), fmt.width, fmt.height, target_mm=p.target_mm, aspect_source=p.aspect_source,
                        frames_for_aspect=frames_from_detections(dets, m.positions), aspect_verify=p.aspect_verify,
                        verify_tol=p.aspect_verify_tol, residual_warn=p.aspect_residual_warn,
                        max_skew_warn_deg=p.max_skew_warn_deg)
            persp = res.to_dict()
            if res.estimate is not None:
                persp["estimate"] = {k: v for k, v in persp["estimate"].items() if k != "per_frame"}
        except PerspectiveError as e:
            warnings.append(f"台形補正を計算できません: {e}")
        images = {}
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        img_dir = self.store.root / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        raw = img_dir / f"{stamp}-frame.jpg"        # 生のフレーム（GUI の台形補正の手動調整の背景）
        cv2.imwrite(str(raw), frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
        images["frame"] = str(raw)
        ov = img_dir / f"{stamp}-measure.jpg"
        cv2.imwrite(str(ov), vdet.draw_overlay(frame, dets[-1], m), [cv2.IMWRITE_JPEG_QUALITY, 90])
        images["overlay"] = str(ov)
        if persp is not None:
            rect = CropRect(**persp["rect"])
            rectified, _ = warp_like_shader(frame, np.array(persp["matrix"]))
            try:
                m2, d2 = redetect(rectified, det, ids)
                v = self.cfg.verify
                j = judge(rect_corners_edge(rect) - 0.5, quad_of(m2), v.tol, v.scale_tol, v.residual_tol,
                          (fmt.width, fmt.height))
                pred = {"max_err": j.max_err, "verdict": j.verdict, **shape_metrics(m2, d2, ids)}
            except vdet.MeasurementFailed as e:
                pred = {"error": str(e)}
                warnings.append(f"補正の予測（再検出）に失敗しました: {e}")
            sim = rectified.copy()
            cv2.rectangle(sim, (rect.x, rect.y), (rect.x + rect.w - 1, rect.y + rect.h - 1), (0, 255, 0), 3)
            sp = img_dir / f"{stamp}-rectified-sim.jpg"
            cv2.imwrite(str(sp), sim, [cv2.IMWRITE_JPEG_QUALITY, 90])
            images["rectified_sim"] = str(sp)

        md = m.to_dict()
        rec = MeasurementRecord(
            timestamp=now_iso(),
            camera={"identity": vars(self.cfg.camera.identity), "node": node, "link": resolved.link},
            format={"width": fmt.width, "height": fmt.height, "fourcc": fmt.fourcc, "fps": fmt.fps},
            markers={k: md[k] for k in ("ids", "positions", "corners", "corner_std", "frames_valid", "frames_total")},
            bbox=m.crop, perspective=persp, prediction=pred,
            warnings=warnings + self._bbox_warnings(m.warnings, persp is not None)
            + (list(persp["warnings"]) if persp else []), label=label, images=dict(images))
        path = self.store.save_measurement(rec)
        rec = self.store.load_measurement(path)   # 保存した形（JSON）にそろえる（タプル → リストなど）
        self.store.log({"cmd": "measure", "label": label, "history": str(path), "bbox": vars(m.crop),
                        "rect": persp["rect"] if persp else None, "repeatability": repeat, "prediction": pred})
        return MeasureResult(rec, path, images, repeat)
