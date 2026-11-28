"""GUI のコントローラ（docs/DESIGN_phase3.md 4章・5章）。

段階 3-2: 設定・OBS の状態・最新の計測結果を読み込んで表示する（読み取りのみ。ボタンの処理は 3-3 以降）。
段階 3-3 で状態遷移・作業スレッド・確認ダイアログを加える。
"""

from __future__ import annotations

from pathlib import Path

import cv2

from obs_autocrop.app.corners import current_quad
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import MeasurementRecord, StateStore, StoreError
from obs_autocrop.gui.main_window import ANCHOR_LABELS, MainWindow
from obs_autocrop.gui.preview import GREEN, YELLOW, Overlay
from obs_autocrop.gui.state import State


class Controller:
    def __init__(self, win: MainWindow, cfg: AppConfig, platform, store: StateStore):
        self.win, self.cfg, self.platform, self.store = win, cfg, platform, store
        self.state = State.IDLE
        self.record: MeasurementRecord | None = None
        win.actionTriggered.connect(self.on_action)
        win.set_anchor(cfg.layout.anchor)
        self.load()

    @property
    def perspective(self) -> bool:
        return self.cfg.mode == CropMode.PERSPECTIVE

    def set_state(self, state: State) -> None:
        self.state = state
        self.win.set_state(state, perspective=self.perspective, has_measurement=self.record is not None)

    # ------------------------------------------------------------ 読み込み

    def load(self) -> None:
        cfg, w = self.cfg, self.win
        f = cfg.camera.format
        w.set_status(mode="台形補正（perspective）" if self.perspective else "補正なし（bbox）",
                     camera=f"{cfg.camera.identity.describe()}  {f.width}×{f.height} {f.fourcc}",
                     layout=ANCHOR_LABELS.get(cfg.layout.anchor, cfg.layout.anchor),
                     obs="起動中（未接続）" if self.platform.obs_process.is_running() else "終了中")
        for warn in cfg.warnings:
            w.log(f"config.toml: {warn}", "warn")
        try:
            self.record = self.store.load_measurement()
        except StoreError as e:
            self.record = None
            w.set_status(measurement="なし")
            w.log(str(e))
        if self.record is not None:
            self.show_record(self.record)
        self.set_state(State.IDLE)
        w.log(f"設定: {cfg.path}  状態ファイル: {self.store.root}")

    def show_record(self, rec: MeasurementRecord) -> None:
        w = self.win
        r = rec.perspective_rect
        w.set_status(measurement=f"{rec.timestamp}{'（' + rec.label + '）' if rec.label else ''}"
                     + (f"  R {r.w}×{r.h}" if r else f"  外接矩形 {rec.bbox.w}×{rec.bbox.h}"))
        w.set_crop(rec.crop_for(self.cfg.mode) if (r or not self.perspective) else rec.bbox, rec.frame_size)
        img_path = rec.images.get("frame") or rec.images.get("overlay")
        img = cv2.imread(img_path) if img_path and Path(img_path).exists() else None
        if img is None:
            w.log("計測時の画像がありません（計測し直すと表示されます）", "warn")
            return
        w.measured_view.set_image(img)
        quad = current_quad(rec) if rec.perspective else [tuple(rec.markers["corners"][str(rec.markers["positions"][p])])
                                                          for p in ("top-left", "top-right", "bottom-right", "bottom-left")]
        b = rec.bbox
        overlays = [Overlay("poly", quad, YELLOW, 2, "外側の四隅"),
                    Overlay("rect", [(b.x, b.y), (b.x + b.w, b.y + b.h)], GREEN, 2, "外接矩形（補正なし）")]
        w.measured_view.set_overlays(overlays)
        w.measured_view.set_badge(f"計測 {rec.timestamp}")
        if rec.perspective and rec.images.get("frame"):
            w.corner_editor.set_image(img)
            w.corner_editor.set_corners(quad)
            w.corner_editor.rect_r = ((r.x, r.y), (r.x + r.w, r.y + r.h))

    # ------------------------------------------------------------ 操作（3-3 以降）

    def on_action(self, name: str) -> None:
        self.win.log(f"「{name}」は段階 3-3 以降で組み込みます（いまは表示のみ）", "warn")
