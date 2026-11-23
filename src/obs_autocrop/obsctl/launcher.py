"""OBS の起動（PLAN.md 6.4、docs/DESIGN_phase2.md 3.3）。OS 非依存（起動の方法は ObsProcess に任せる）。

OBS の終了は行わない（ユーザーが操作する）。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from obs_autocrop.models import ObsRunning


class Launcher:
    def __init__(self, process, log_dir: Path, collection: str = "", scene: str = "",
                 extra_args: tuple[str, ...] = ()):
        """process: ObsProcess（is_running / launch）。log_dir: OBS の出力を書き出すディレクトリ。"""
        self.process = process
        self.log_dir = Path(log_dir)
        self.collection, self.scene, self.extra_args = collection, scene, tuple(extra_args)
        self.log_path: Path | None = None

    def is_running(self) -> bool:
        return self.process.is_running()

    def ensure_stopped(self) -> None:
        if self.process.is_running():
            raise ObsRunning("OBS が起動中です。カメラで計測するため、OBS を終了してから実行してください")

    def launch(self):
        """OBS を起動し、出力を log_dir/obs-<時刻>.log に書き出す。Popen を返す。"""
        if self.process.is_running():
            raise ObsRunning("OBS は既に起動しています")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.log_dir / f"obs-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
        return self.process.launch(self.collection or None, self.scene or None, list(self.extra_args), self.log_path)
