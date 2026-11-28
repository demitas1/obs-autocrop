"""カメラのライブプレビュー（docs/DESIGN_phase3.md 3章・5.2、段階 3-4）。Qt に依存しない。

計測の前に、マーカーが 4 枚とも写っているか・置き方・ピントを確かめるための縮小映像と検出結果を作る。
カメラの開き方（形式、コントロール）は計測（Measurer）と同じ。OBS の終了中だけ使える。

- analyze: 1 フレームを縮小して検出し、表示用の画像と検出結果（元のフレームの座標）を返す。
- LivePreview.run: カメラを開き、止めるよう言われるまで fps ごとに analyze して on_frame に渡す。終わると必ず解放する。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

import cv2
import numpy as np

from obs_autocrop.app.measure import Measurer
from obs_autocrop.models import ObsRunning
from obs_autocrop.vision import capture as vcap
from obs_autocrop.vision import detect as vdet

@dataclass
class LiveInfo:
    frame_size: tuple[int, int]                   # 元のフレーム（幅, 高さ）
    scale: float                                  # 表示用の画像の画素 / 元のフレームの画素
    markers: dict[int, list[np.ndarray]] = field(default_factory=dict)   # ID → 角（4×2、元のフレームの座標）
    ids: tuple[int, ...] = (0, 1, 2, 3)           # 使うマーカーの ID（設定）
    quad: list[tuple[float, float]] | None = None  # 外側の四隅（左上・右上・右下・左下）。4 枚そろったときだけ
    detect_ms: float = 0.0

    @property
    def found(self) -> list[int]:
        return [i for i in self.ids if len(self.markers.get(i, [])) == 1]

    @property
    def missing(self) -> list[int]:
        return [i for i in self.ids if not self.markers.get(i)]

    @property
    def duplicates(self) -> list[int]:
        return [i for i in self.ids if len(self.markers.get(i, [])) > 1]

    @property
    def others(self) -> list[int]:
        return sorted(i for i in self.markers if i not in self.ids)

    @property
    def ready(self) -> bool:
        return self.quad is not None

    def summary(self) -> str:
        s = f"マーカー {len(self.found)}/{len(self.ids)}"
        if self.missing:
            s += f"  見つからない ID {', '.join(map(str, self.missing))}"
        if self.duplicates:
            s += f"  重複 ID {', '.join(map(str, self.duplicates))}"
        if self.others:
            s += f"  対象外の ID {', '.join(map(str, self.others))}"
        return s


def _resize(img: np.ndarray, max_w: int) -> tuple[np.ndarray, float]:
    h, w = img.shape[:2]
    if w <= max_w:
        return img, 1.0
    s = max_w / w
    return cv2.resize(img, (max_w, round(h * s)), interpolation=cv2.INTER_AREA), s


def analyze(frame: np.ndarray, detector, ids: tuple[int, ...], *, detect_max_w: int = 1920,
            display_max_w: int = 1280) -> tuple[np.ndarray, LiveInfo]:
    """縮小して検出する（4K のままでは 1 枚 60ms 程度かかるため。プレビューの確認には十分）。"""
    h, w = frame.shape[:2]
    small_det, sd = _resize(frame, detect_max_w)
    t0 = time.perf_counter()
    dets = vdet.detect(small_det, detector)
    ms = (time.perf_counter() - t0) * 1000
    markers = {i: [(c + 0.5) / sd - 0.5 for c in cs] for i, cs in dets.items()}   # 画素中心の座標で戻す
    info = LiveInfo((w, h), 1.0, markers, tuple(ids), None, ms)
    if not info.missing and not info.duplicates:
        sel = {i: markers[i][0] for i in ids}
        k = vdet.outer_corner_index(sel)
        pts = {i: tuple(float(v) for v in sel[i][k[i]]) for i in ids}
        try:
            info.quad = [pts[i] for i in vdet.assign_positions(pts)]
        except vdet.MeasurementFailed:
            info.quad = None
    display, info.scale = _resize(frame, display_max_w)
    return display, info


class LivePreview:
    """カメラを開いて縮小映像と検出結果を流す（作業スレッドとは別のスレッドで run を呼ぶ）。"""

    def __init__(self, cfg, platform, store, ui, *, fps: float = 5.0, display_max_w: int = 1280):
        self.cfg, self.platform, self.ui = cfg, platform, ui
        self.measurer = Measurer(cfg, platform, store, ui)
        self.fps = fps
        self.display_max_w = display_max_w

    def run(self, should_stop: Callable[[], bool], on_frame: Callable[[np.ndarray, LiveInfo], None]) -> None:
        if self.platform.obs_process.is_running():
            raise ObsRunning("OBS が起動中です。カメラを開けないため、OBS を終了してからプレビューしてください")
        node = self.platform.camera_locator.resolve(self.cfg.camera.identity).node
        fmt, warnings = self.measurer.capture_format()
        warnings += self.measurer.apply_controls(node)
        for w in warnings:
            self.ui.warn(w)
        self.ui.info(f"カメラのプレビュー: {node}  {fmt}（縮小して {self.fps:g}fps 程度で表示）")
        det = self.measurer.detector()
        ids = tuple(self.cfg.markers.ids)
        interval = 1.0 / self.fps
        last = 0.0
        with vcap.open_camera(self.platform.capture_backend, node, fmt) as cap:
            while not should_stop():
                if not cap.grab():                    # 取り込みは毎フレーム（古いフレームをためない）、デコードは間引く
                    raise vcap.CaptureError("フレームを取得できません")
                now = time.monotonic()
                if now - last < interval:
                    continue
                last = now
                ok, frame = cap.retrieve()
                if not ok or frame is None:
                    raise vcap.CaptureError("フレームを取得できません")
                if frame.shape[:2] != (fmt.height, fmt.width):
                    raise vcap.FormatMismatch(f"フレームの実寸 {frame.shape[1]}x{frame.shape[0]} が {fmt} と一致しません")
                on_frame(*analyze(frame, det, ids, display_max_w=self.display_max_w))
