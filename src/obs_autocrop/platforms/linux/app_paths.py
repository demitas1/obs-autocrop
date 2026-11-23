"""AppPaths の Linux 実装: XDG Base Directory（docs/DESIGN_phase2.md 3.2）。"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "obs-autocrop"


class LinuxAppPaths:
    def __init__(self, state_dir: Path | str | None = None):
        self._state = Path(state_dir).expanduser() if state_dir else None

    def state_dir(self) -> Path:
        if self._state:
            return self._state
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
        return Path(base) / APP_NAME

    def log_dir(self) -> Path:
        return self.state_dir() / "logs"
