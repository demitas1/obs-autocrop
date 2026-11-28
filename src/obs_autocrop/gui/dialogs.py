"""ダイアログ（docs/DESIGN_phase3.md 1章の決定 3、3章）。

ConfirmDialog: 確認。「このセッションでは確認しない」で種類ごとに省略できる（ConfirmPolicy が覚える）。
show_error: エラーの種類ごとのメッセージ。
MarkersDialog: マーカーの生成（CLI の markers generate と同じ項目）。
SceneWriteDialog: シーンファイルの書き込み（変更の一覧を見せてから書き込む）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
                             QLineEdit, QMessageBox, QPushButton, QSpinBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                             QWidget)

# 確認の種類（「このセッションでは確認しない」の単位）
CONFIRM_KINDS = {
    "apply": "適用",
    "verify": "確認（verify）",
    "transition": "トランジション",
    "launch_obs": "OBS の起動",
    "perspective_filter": "射影補正のフィルタの変更",
    "scene_write": "シーンファイルの書き込み",
    "restore": "元に戻す",
}


@dataclass
class ConfirmPolicy:
    """セッション中に省略する確認の種類。GUI を閉じると元に戻る（保存しない）。"""

    skipped: set[str] = field(default_factory=set)

    def should_ask(self, kind: str) -> bool:
        return kind not in self.skipped

    def skip(self, kind: str) -> None:
        self.skipped.add(kind)

    def reset(self) -> None:
        self.skipped.clear()


class ConfirmDialog(QDialog):
    def __init__(self, title: str, message: str, kind: str, parent: QWidget | None = None,
                 detail: str = "", ok_text: str = "実行", allow_skip: bool = True):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.kind = kind
        lay = QVBoxLayout(self)
        msg = QLabel(message)
        msg.setWordWrap(True)
        lay.addWidget(msg)
        if detail:
            d = QLabel(detail)
            d.setWordWrap(True)
            d.setStyleSheet("color: palette(mid);")
            lay.addWidget(d)
        self.skip_box = QCheckBox(f"このセッションでは「{CONFIRM_KINDS.get(kind, kind)}」を確認しない")
        self.skip_box.setVisible(allow_skip)
        lay.addWidget(self.skip_box)
        bb = QDialogButtonBox()
        self.ok_btn = bb.addButton(ok_text, QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton("キャンセル", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.setMinimumWidth(420)

    @property
    def skip_requested(self) -> bool:
        return self.skip_box.isChecked()


def ask(parent, policy: ConfirmPolicy, kind: str, title: str, message: str, detail: str = "",
        ok_text: str = "実行", allow_skip: bool = True) -> bool:
    """確認する（省略済みなら True）。「確認しない」にチェックして実行したら、以後その種類は省略する。"""
    if allow_skip and not policy.should_ask(kind):
        return True
    dlg = ConfirmDialog(title, message, kind, parent, detail, ok_text, allow_skip)
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    if ok and dlg.skip_requested:
        policy.skip(kind)
    return ok


# エラーの種類（app.errors.ExitCode の分類）ごとの見出し
ERROR_TITLES = {
    1: "判定が NG です",
    2: "設定の誤り",
    3: "OBS の状態が操作の前提と違います",
    4: "整合チェックに失敗しました",
    5: "カメラ・計測のエラー",
    6: "中止しました",
}


def show_error(parent, code: int, message: str, hint: str = "") -> None:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if code in (1, 6) else QMessageBox.Icon.Critical)
    box.setWindowTitle("obs-autocrop")
    box.setText(ERROR_TITLES.get(code, "エラー"))
    box.setInformativeText(message + (f"\n\n{hint}" if hint else ""))
    box.exec()


class MarkersDialog(QDialog):
    """マーカーの生成（1 辺の大きさ、dpi、出力先）。"""

    def __init__(self, parent=None, out_dir: str = ""):
        super().__init__(parent)
        self.setWindowTitle("マーカーの生成")
        form = QFormLayout(self)
        self.size_mm = QDoubleSpinBox()
        self.size_mm.setRange(5, 200)
        self.size_mm.setValue(30)
        self.size_mm.setSuffix(" mm")
        self.dpi = QSpinBox()
        self.dpi.setRange(150, 1200)
        self.dpi.setValue(300)
        self.out = QLineEdit(out_dir)
        form.addRow("1 辺の大きさ", self.size_mm)
        form.addRow("解像度（dpi）", self.dpi)
        form.addRow("出力先", self.out)
        note = QLabel("等倍（100%、ページに合わせない）で印刷し、ページ下の 50mm のスケールを定規で確認してください。\n"
                      "台形補正で縦横比をマーカーから推定する場合は、100px 以上に写る大きさにします（4K で 30mm なら約 230px）。")
        note.setWordWrap(True)
        form.addRow(note)
        bb = QDialogButtonBox()
        bb.addButton("作成", QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton("キャンセル", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)


class SceneWriteDialog(QDialog):
    """シーンファイルの書き込み（OBS の終了中のみ。変更の一覧を見せる）。"""

    def __init__(self, parent=None, changes: list[tuple[str, object, object]] | None = None, path: str = ""):
        super().__init__(parent)
        self.setWindowTitle("シーンファイルの書き込み")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"シーンコレクション: {path}"))
        tree = QTreeWidget()
        tree.setHeaderLabels(["項目", "現在", "変更後"])
        for k, old, new in changes or []:
            tree.addTopLevelItem(QTreeWidgetItem([k, str(old), str(new)]))
        tree.resizeColumnToContents(0)
        lay.addWidget(tree)
        note = QLabel("書き込む前にバックアップを取ります。OBS の起動中は書き込めません。framerate は書き込みません。")
        note.setWordWrap(True)
        lay.addWidget(note)
        row = QHBoxLayout()
        row.addStretch(1)
        self.write_btn = QPushButton("書き込む")
        self.write_btn.setEnabled(bool(changes))
        cancel = QPushButton("閉じる")
        self.write_btn.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        row.addWidget(self.write_btn)
        row.addWidget(cancel)
        lay.addLayout(row)
        self.resize(560, 300)
        if not changes:
            lay.insertWidget(1, QLabel("変更はありません。"), alignment=Qt.AlignmentFlag.AlignLeft)
