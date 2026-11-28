"""計測結果の適用（docs/DESIGN_phase2.md 3.4。OBS の起動中に実行する）。

整合チェック → スナップショット → 射影補正の行列とクロップ → ソースサイズの確認 → 自動配置。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from obs_autocrop.app.errors import ConsistencyError
from obs_autocrop.app.session import LayoutResult, ObsSession
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import MeasurementRecord, StateStore
from obs_autocrop.models import CropRect


@dataclass
class ApplyResult:
    mode: str
    crop: CropRect
    size: tuple[int, int]
    snapshot: Path
    layout: LayoutResult | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def size_ok(self) -> bool:
        return tuple(self.size) == (self.crop.w, self.crop.h)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["snapshot"] = str(self.snapshot)
        d["size_ok"] = self.size_ok
        return d


class Applier:
    def __init__(self, cfg: AppConfig, session: ObsSession, store: StateStore, ui):
        self.cfg, self.session, self.store, self.ui = cfg, session, store, ui
        self.snapshot_path: Path | None = None   # 適用前のスナップショット（保存した時点で設定。失敗時の戻し用）

    def decide_transition(self, transition: bool | None) -> bool:
        """Studio モードのトランジション。None なら確認する（配信・録画中は既定で「しない」）。"""
        if transition is not None:
            return transition
        if not self.session.ws.studio_mode():
            return False
        active = self.session.output_active()
        return self.ui.confirm("Studio モードです。配置をプログラムにも反映するためトランジションを実行しますか"
                               + ("（配信・録画中です。出力が切り替わります）" if active else ""), default=False, kind="transition")

    def apply(self, rec: MeasurementRecord, mode: CropMode, *, layout: bool = True, anchor: str | None = None,
              transition: bool | None = None, force: bool = False) -> ApplyResult:
        crop = rec.crop_for(mode)          # 台形補正の結果がなければここで StoreError
        problems = self.session.check_consistency(rec.frame_size, rec.camera.get("node"), mode)
        warnings = []
        if problems:
            if not force:
                raise ConsistencyError(problems)
            warnings += [f"（--force）{p}" for p in problems]
        snap = self.store.save_snapshot(self.session.snapshot())
        self.snapshot_path = snap
        self.session.set_perspective(rec.perspective_matrix if mode == CropMode.PERSPECTIVE else None)
        size = self.session.set_crop(crop)
        res = ApplyResult(mode.value, crop, size, snap, None, warnings)
        if not res.size_ok:
            warnings.append(f"ソースのサイズ {size[0]}×{size[1]} がクロップ {crop.w}×{crop.h} と一致しません")
        if layout:
            res.layout = self.session.layout(anchor, self.decide_transition(transition))
        self.store.log({"cmd": "apply", "measurement": rec.timestamp, **res.to_dict()})
        return res
