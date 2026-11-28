"""ダイアログ（docs/DESIGN_phase3.md 1章の決定 3、3章）。

ConfirmDialog: 確認。「このセッションでは確認しない」で種類ごとに省略できる（ConfirmPolicy が覚える）。
show_error: エラーの種類ごとのメッセージ。
MarkersDialog: マーカーの生成（CLI の markers generate と同じ項目）。
SceneWriteDialog: シーンファイルの書き込み（変更の一覧を見せてから書き込む）。
ApplyDialog: 適用の質問をまとめて聞く（docs/UI_FLOW_phase3.md 7.2、段階 3-5b）。
ask_close / ask_transition / inform: 閉じるときの確認、配信・録画中のトランジションの確認、お知らせ。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
                             QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout, QWidget)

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


# ---------------------------------------------------------------- 段階 3-5b

@dataclass
class ApplyChoice:
    anchor: str
    transition: bool


@dataclass
class ApplyInfo:
    """適用のダイアログに出す内容（コントローラが計測結果と OBS の状態から作る）。"""
    measurement: str                 # 時刻・ラベル
    mode: str                        # 表示用（台形補正／補正なし）
    crop: str                        # x・y・w・h
    anchor: str                      # 配置の初期値
    anchors: dict[str, str]          # 配置の名前 → 表示名
    filter_action: str = ""          # "install" | "reinstall" | ""（射影補正のフィルタを追加・作り直す必要がある）
    studio: bool = False
    output_active: bool = False      # 配信中・録画中
    layout: bool = True              # [layout] enabled
    unsaved_adjust: bool = False     # 映す範囲の微調整を保存していない


class ApplyDialog(QDialog):
    def __init__(self, info: ApplyInfo, parent: QWidget | None = None, allow_skip: bool = True):
        super().__init__(parent)
        self.setWindowTitle("適用")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("OBS の射影補正・クロップ・配置を変更します。"))
        form = QFormLayout()
        form.addRow("計測結果", QLabel(info.measurement))
        form.addRow("モード", QLabel(info.mode))
        form.addRow("クロップ", QLabel(info.crop))
        self.anchor = QComboBox()
        for k, label in info.anchors.items():
            self.anchor.addItem(label, k)
        self.anchor.setCurrentIndex(max(0, list(info.anchors).index(info.anchor) if info.anchor in info.anchors else 0))
        self.anchor.setEnabled(info.layout)
        form.addRow("配置", self.anchor if info.layout else QLabel("しない（[layout] enabled = false）"))
        lay.addLayout(form)
        notes = []
        if info.unsaved_adjust:
            notes.append("映す範囲の微調整または四隅の手動調整を保存していません。適用すると計測結果の値（上のクロップ）"
                         "に置き換わります（残すには先に保存）。")
        if info.filter_action == "install":
            notes.append("射影補正のフィルタがないため、カメラのソースの先頭に追加します（シーンコレクションが変わります）。")
        elif info.filter_action == "reinstall":
            notes.append("射影補正のフィルタのシェーダーが古いため、作り直します。")
        self.transition_box = QCheckBox("トランジションする（プログラムにも反映）")
        self.transition_box.setChecked(True)
        self.transition_box.setVisible(info.studio and info.output_active)
        if info.studio and not info.output_active:
            notes.append("Studio モードです。配置をプログラムにも反映するため、続けてトランジションします。")
        elif info.studio:
            notes.append("配信・録画中です。トランジションすると出力が切り替わります。しない場合、フィルタの変更は"
                         "プログラムにも効きますが配置はプレビュー側だけなので、プログラムの映像の大きさ・位置がずれます。")
        notes.append("整合チェックで Crop/Pad を一瞬外します。適用前の状態は保存し、「元に戻す」で取り消せます。"
                     "途中で失敗した場合は自動で適用前に戻します。")
        for n in notes:
            lab = QLabel(n)
            lab.setWordWrap(True)
            lay.addWidget(lab)
        lay.addWidget(self.transition_box)
        self.skip_box = QCheckBox("このセッションでは確認しない（次からは今回の選択で適用）")
        self.skip_box.setVisible(allow_skip)
        lay.addWidget(self.skip_box)
        bb = QDialogButtonBox()
        bb.addButton("適用", QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton("中止", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def choice(self) -> ApplyChoice:
        return ApplyChoice(self.anchor.currentData(), self.transition_box.isChecked() if
                           self.transition_box.isVisibleTo(self) else True)


def ask_apply(parent, info: ApplyInfo, allow_skip: bool = True) -> tuple[ApplyChoice | None, bool]:
    """(選択, 以後省略するか)。中止なら (None, False)。"""
    dlg = ApplyDialog(info, parent, allow_skip)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None, False
    return dlg.choice(), dlg.skip_box.isChecked()


def ask_transition(parent, what: str) -> bool:
    """配信・録画中のトランジションの確認（Studio モード）。"""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle("トランジション")
    box.setText(f"配信・録画中です。{what}をプログラムにも反映するためトランジションしますか。")
    box.setInformativeText("しない場合、プログラムの映像の大きさ・位置がプレビューとずれたままになります。")
    yes = box.addButton("する", QMessageBox.ButtonRole.YesRole)
    box.addButton("しない", QMessageBox.ButtonRole.NoRole)
    box.exec()
    return box.clickedButton() is yes


def ask_close(parent) -> str:
    """閉じるときの確認。"keep"（変更を残して閉じる）| "revert"（開始時に戻して閉じる）| "cancel"。"""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle("obs-autocrop を閉じる")
    box.setText("この作業で OBS を変更しています。")
    box.setInformativeText("変更は OBS の終了時にシーンコレクションへ保存されます。")
    keep = box.addButton("変更を残して閉じる", QMessageBox.ButtonRole.AcceptRole)
    revert = box.addButton("開始時に戻して閉じる", QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton("閉じない", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.exec()
    return {id(keep): "keep", id(revert): "revert"}.get(id(box.clickedButton()), "cancel")


def inform(parent, title: str, text: str) -> None:
    QMessageBox.information(parent, title, text)


def ask_corner_leave(parent) -> str:
    """台形補正の手動調整を、保存せずに終えようとしたとき。"save" | "keep"（保存せずに終える）| "cancel"（続ける）。"""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle("台形補正の手動調整")
    box.setText("動かした四隅を保存していません。")
    box.setInformativeText("保存すると次の適用で使われます。保存しない場合も OBS はこのままです"
                           "（確認（verify）は動かした四隅で行います。適用すると保存した計測結果に戻ります）。")
    save = box.addButton("保存して終える", QMessageBox.ButtonRole.AcceptRole)
    keep = box.addButton("保存せずに終える", QMessageBox.ButtonRole.DestructiveRole)
    cont = box.addButton("続ける", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cont)
    box.exec()
    return {id(save): "save", id(keep): "keep"}.get(id(box.clickedButton()), "cancel")
