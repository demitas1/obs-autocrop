"""GUI の起動（obs-autocrop gui、docs/DESIGN_phase3.md）。"""

from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str] | None = None, *, mock: bool = False, state_dir: Path | None = None,
         config_path: Path | None = None, platform=None, connect=None, run: bool = True, poll_ms: int = 2000,
         settle_s: float = 0.5):
    """GUI を開く。run=False ならイベントループに入らずウィンドウを返す（テスト用）。

    mock=False のときは設定を読み込む（設定の誤りは ConfigError。ウィンドウを開く前に送出する）。
    """
    from PyQt6.QtWidgets import QApplication

    from obs_autocrop.gui.main_window import MainWindow

    controller_factory = None
    if not mock:
        from obs_autocrop.app.settings import AppConfig
        from obs_autocrop.app.store import StateStore
        from obs_autocrop.config import DEFAULT_CONFIG_PATH
        from obs_autocrop.platforms import get_platform

        cfg = AppConfig.load(config_path or DEFAULT_CONFIG_PATH)
        plat = platform or get_platform(cfg.raw)
        root = state_dir or (cfg.state_dir or plat.app_paths.state_dir())

        def controller_factory(win):
            from obs_autocrop.gui.controller import Controller
            return Controller(win, cfg, plat, StateStore(root), connect_fn=connect, poll_ms=poll_ms,
                              settle_s=settle_s)

    app = QApplication.instance() or QApplication(sys.argv[:1] + list(argv or []))
    app.setStyle("Fusion")
    win = MainWindow("obs-autocrop（モック）" if mock else "obs-autocrop")
    win._app = app      # QApplication を参照し続ける（run=False で返したときに破棄されないように）
    if mock:
        from obs_autocrop.gui.mock import MockController
        from obs_autocrop.platforms.linux.app_paths import LinuxAppPaths
        win._controller = MockController(win, state_dir or LinuxAppPaths().state_dir())
    else:
        win._controller = controller_factory(win)
    win.show()
    if not run:
        return win
    return app.exec()
