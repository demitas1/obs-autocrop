import os

import pytest

# GUI のテスト（pytest-qt）は画面なしで実行する（docs/DESIGN_phase3.md 6章）
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _no_modal_dialogs(monkeypatch):
    """画面なしではモーダルのダイアログに誰も答えず、テストが止まる。差し替えずに開いたら失敗させる。

    個々のテストはダイアログのクラス（ConfirmDialog など）の exec や dialogs.ask を差し替えて使う。
    """
    try:
        from PyQt6.QtWidgets import QDialog, QInputDialog, QMessageBox
    except ImportError:
        return

    def fail(*args, **kwargs):
        raise AssertionError("テスト中に差し替えていないモーダルのダイアログを開きました")
    monkeypatch.setattr(QDialog, "exec", fail)
    monkeypatch.setattr(QMessageBox, "exec", fail)
    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(fail))
    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(fail))
