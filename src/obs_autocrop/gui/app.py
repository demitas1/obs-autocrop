"""GUI の起動（obs-autocrop gui、docs/DESIGN_phase3.md）。"""

from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str] | None = None, *, mock: bool = False, state_dir: Path | None = None) -> int:
    from PyQt6.QtWidgets import QApplication

    from obs_autocrop.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv[:1] + list(argv or []))
    app.setStyle("Fusion")
    win = MainWindow("obs-autocrop（モック）" if mock else "obs-autocrop")
    if not mock:
        raise NotImplementedError("GUI の機能は段階 3-3 以降で組み込みます。いまは --mock で画面のモックを表示できます")
    from obs_autocrop.gui.mock import MockController
    from obs_autocrop.platforms.linux.app_paths import LinuxAppPaths

    win._controller = MockController(win, state_dir or LinuxAppPaths().state_dir())
    win.show()
    return app.exec()
