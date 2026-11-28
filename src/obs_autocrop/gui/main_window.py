"""メインウィンドウ（docs/DESIGN_phase3.md 3章）。

画面部品の配置と、ユーザーの操作をシグナルで知らせることだけを担う。処理は持たない
（段階 3-1 ではモックのコントローラ、3-3 以降は本物の Controller がつながる）。
"""

from __future__ import annotations

import html

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QAction, QFont, QKeySequence
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                             QMainWindow, QMenu, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox,
                             QSplitter, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from obs_autocrop.gui.preview import CornerEditor, PreviewView
from obs_autocrop.gui.state import ACTIONS, LABELS, State, enabled_actions, steps
from obs_autocrop.models import CropRect
from obs_autocrop.obsctl.layout import ANCHORS

ANCHOR_LABELS = {"top-left": "左寄せ（top-left）", "top-center": "中央揃え（top-center）", "top-right": "右寄せ（top-right）"}
VERDICT_STYLE = {
    "OK": ("OK（四隅が一致）", "#1e8e3e"),
    "OK_SCALED": ("OK_SCALED（形は一致・倍率差あり）", "#b07d00"),
    "NG": ("NG（四隅がずれています）", "#c5221f"),
    "": ("—", "palette(mid)"),
}
TABS = ("camera", "measured", "obs", "corners")
MEASURED_VIEWS = ("計測時の画像（外側の四隅・外接矩形）", "補正の予測（R の範囲）")


class StepSpinBox(QSpinBox):
    """矢印キー・ホイールで 1、Shift を押しながらで 10 ずつ変わる。"""

    def stepBy(self, steps: int) -> None:
        from PyQt6.QtWidgets import QApplication
        if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
            steps *= 10
        super().stepBy(steps)


class MainWindow(QMainWindow):
    actionTriggered = pyqtSignal(str)        # ACTIONS の名前（"measure" など）と、メニューの "restore_latest" など
    cropEdited = pyqtSignal(object)          # CropRect（ユーザーがスピンボックスを変えたとき）
    cornersEdited = pyqtSignal(list)         # 四隅（画像座標）
    anchorChanged = pyqtSignal(str)
    cornerEditToggled = pyqtSignal(bool)
    closing = pyqtSignal()                   # ウィンドウを閉じる直前（コントローラの後始末）

    def __init__(self, title: str = "obs-autocrop"):
        super().__init__()
        self.setWindowTitle(title)
        self.resize(1400, 860)
        self.buttons: dict[str, QWidget] = {}
        self.menu_actions: dict[str, QAction] = {}
        self._build_menu()
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_preview())
        split.addWidget(self._build_side())
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([1000, 400])
        self.setCentralWidget(split)
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(200)
        self.progress.setRange(0, 0)
        self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.close_guard = None                # () -> bool。False なら閉じない（コントローラが設定）
        self.set_state(State.IDLE, perspective=True, has_measurement=False)
        self.set_steps(steps(State.IDLE, has_measurement=False, connected=False, applied=False))

    # ------------------------------------------------------------ 組み立て

    def _build_menu(self) -> None:
        m = self.menuBar()
        f = m.addMenu("ファイル(&F)")
        self._menu_action(f, "markers", "マーカーの生成…")
        self._menu_action(f, "open_state_dir", "状態ファイルの場所を表示")
        f.addSeparator()
        quit_act = f.addAction("終了")
        quit_act.setShortcut(QKeySequence.StandardKey.Quit)
        quit_act.triggered.connect(self.close)
        o = m.addMenu("OBS(&O)")
        self._menu_action(o, "scene_write", "シーンファイルの書き込み…（OBS 終了中）")
        pf = o.addMenu("射影補正のフィルタ")
        self._menu_action(pf, "perspective_install", "追加")
        self._menu_action(pf, "perspective_reinstall", "作り直し（シェーダーの版を更新）")
        self._menu_action(pf, "perspective_remove", "削除")
        self.perspective_menu = pf
        h = m.addMenu("ヘルプ(&H)")
        self._menu_action(h, "help", "使い方（docs/manual-test-gui.md）")

    def _menu_action(self, menu: QMenu, name: str, text: str) -> QAction:
        act = menu.addAction(text)
        act.triggered.connect(lambda _=False, n=name: self.actionTriggered.emit(n))
        self.menu_actions[name] = act
        return act

    def _build_preview(self) -> QWidget:
        self.tabs = QTabWidget()
        self.camera_view = PreviewView(placeholder="カメラのプレビューは止まっています（「プレビュー開始」）")
        self.measured_view = PreviewView(placeholder="まだ計測していません")
        self.obs_view = PreviewView(placeholder="OBS に接続していません")
        self.corner_editor = CornerEditor()
        self.corner_editor.cornersChanged.connect(self.cornersEdited.emit)

        obs_page = QWidget()
        v = QVBoxLayout(obs_page)
        v.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.grid_box = QCheckBox("グリッド")
        self.grid_box.setChecked(True)
        self.grid_box.toggled.connect(self.obs_view.set_grid)
        self.obs_view.set_grid(True)
        bar.addWidget(self.grid_box)
        bar.addStretch(1)
        self.obs_info = QLabel("")
        bar.addWidget(self.obs_info)
        v.addLayout(bar)
        v.addWidget(self.obs_view, 1)

        measured_page = QWidget()
        v = QVBoxLayout(measured_page)
        v.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.measured_mode = QComboBox()
        self.measured_mode.addItems(MEASURED_VIEWS)
        self.measured_mode.setToolTip("計測時の画像: 外側の四隅（黄）と外接矩形（緑、補正なしのクロップ）。\n"
                                      "補正の予測: 計測時の画像に台形補正をかけた結果と R（OBS で映す範囲）。")
        self.measured_mode.currentIndexChanged.connect(lambda _: self.actionTriggered.emit("measured_view"))
        bar.addWidget(self.measured_mode)
        bar.addStretch(1)
        self.measured_info = QLabel("")
        bar.addWidget(self.measured_info)
        v.addLayout(bar)
        v.addWidget(self.measured_view, 1)

        corner_page = QWidget()
        v = QVBoxLayout(corner_page)
        v.setContentsMargins(0, 0, 0, 0)
        self.corner_help = QLabel("黄色の四隅をドラッグ（または選んで矢印キー、Shift で 10px、Tab で次の角）。"
                                  "青い点線は補正後に写る範囲。結果は「OBS 出力」で確認します。")
        self.corner_help.setWordWrap(True)
        v.addWidget(self.corner_help)
        v.addWidget(self.corner_editor, 1)

        self.tabs.addTab(self.camera_view, "カメラ")
        self.tabs.addTab(measured_page, "計測結果")
        self.tabs.addTab(obs_page, "OBS 出力")
        self.tabs.addTab(corner_page, "台形補正")
        return self.tabs

    def _build_side(self) -> QWidget:
        side = QWidget()
        lay = QVBoxLayout(side)

        self.steps_label = QLabel()
        self.steps_label.setTextFormat(Qt.TextFormat.RichText)
        self.steps_label.setWordWrap(True)
        self.steps_label.setToolTip("作業の段階（✓ 済み、太字は次にすること、赤は確認が NG）")
        lay.addWidget(self.steps_label)

        g = QGroupBox("状態")
        form = QFormLayout(g)
        self.status_labels = {}
        for key, label in (("state", "状態"), ("mode", "モード"), ("camera", "カメラ"), ("obs", "OBS"),
                           ("measurement", "計測結果"), ("layout", "配置")):
            lab = QLabel("—")
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lab.setWordWrap(True)
            form.addRow(label, lab)
            self.status_labels[key] = lab
        self.status_labels["state"].setFont(QFont(self.font().family(), self.font().pointSize() + 1, QFont.Weight.Bold))
        lay.addWidget(g)

        g = QGroupBox("操作")
        grid = QGridLayout(g)
        self.preview_btn = QPushButton("プレビュー開始")
        self.preview_btn.setCheckable(True)
        self.preview_btn.clicked.connect(lambda: self.actionTriggered.emit("preview"))
        self.buttons["preview"] = self.preview_btn
        specs = [("measure", "計測", 0, 1), ("launch_obs", "OBS 起動", 1, 0), ("apply", "適用", 1, 1),
                 ("verify", "確認（verify）", 2, 0)]
        grid.addWidget(self.preview_btn, 0, 0)
        for name, text, r, c in specs:
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, n=name: self.actionTriggered.emit(n))
            grid.addWidget(b, r, c)
            self.buttons[name] = b
        self.restore_btn = QToolButton()
        self.restore_btn.setText("元に戻す")
        self.restore_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.restore_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.restore_btn.setSizePolicy(self.buttons["apply"].sizePolicy())
        rm = QMenu(self.restore_btn)
        self.undo_actions = {
            "restore": rm.addAction("直前の操作を取り消す", lambda: self.actionTriggered.emit("restore")),
            "restore_start": rm.addAction("開始時に戻す（すべて取り消す）",
                                          lambda: self.actionTriggered.emit("restore_start")),
        }
        rm.addSeparator()
        self.undo_actions["restore_pick"] = rm.addAction("スナップショットの一覧から選ぶ…",
                                                         lambda: self.actionTriggered.emit("restore_pick"))
        self.restore_btn.setMenu(rm)
        self.restore_btn.clicked.connect(lambda: self.actionTriggered.emit("restore"))
        grid.addWidget(self.restore_btn, 2, 1)
        self.buttons["restore"] = self.restore_btn
        row = QHBoxLayout()
        self.layout_btn = QPushButton("配置")
        self.layout_btn.clicked.connect(lambda: self.actionTriggered.emit("layout"))
        self.anchor_combo = QComboBox()
        for a in ANCHORS:
            self.anchor_combo.addItem(ANCHOR_LABELS[a], a)
        self.anchor_combo.currentIndexChanged.connect(
            lambda _: self.anchorChanged.emit(self.anchor_combo.currentData()))
        row.addWidget(self.layout_btn)
        row.addWidget(self.anchor_combo, 1)
        grid.addLayout(row, 3, 0, 1, 2)
        self.buttons["layout"] = self.layout_btn
        lay.addWidget(g)

        g = QGroupBox("映す範囲を微調整")
        v = QVBoxLayout(g)
        row = QHBoxLayout()
        self.crop_spins = {}
        for key in ("x", "y", "w", "h"):
            row.addWidget(QLabel(key))
            sp = StepSpinBox()
            sp.setRange(0, 9999)
            sp.setKeyboardTracking(False)
            sp.setToolTip({"x": "左端の位置", "y": "上端の位置", "w": "幅", "h": "高さ"}[key]
                          + "（カメラ映像のピクセル）。矢印キーで 1px、Shift を押しながらで 10px")
            sp.valueChanged.connect(lambda _v, k=key: self._on_crop_spin(k))
            row.addWidget(sp, 1)
            self.crop_spins[key] = sp
        v.addLayout(row)
        self.aspect_box = QCheckBox("縦横比を固定")
        self.aspect_box.setChecked(True)
        self.aspect_box.setToolTip("w か h を変えると、もう一方を縦横比が変わらないように合わせる")
        self.aspect_box.toggled.connect(self._on_aspect_toggled)
        self.aspect_label = QLabel("")
        row = QHBoxLayout()
        row.addWidget(self.aspect_box)
        row.addStretch(1)
        row.addWidget(self.aspect_label)
        v.addLayout(row)
        self._aspect: float | None = None     # 固定する縦横比（w / h）
        row = QHBoxLayout()
        for name, text in (("crop_reset", "計測値に戻す"), ("crop_save", "保存")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, n=name: self.actionTriggered.emit(n))
            row.addWidget(b)
            self.buttons[name] = b
        v.addLayout(row)
        self.corner_box = QCheckBox("台形補正の手動調整")
        self.corner_box.setToolTip("台形補正の四隅を手で動かして、補正後の形を直す（「台形補正」タブ）")
        self.corner_box.toggled.connect(self.cornerEditToggled.emit)
        v.addWidget(self.corner_box)
        self.buttons["corner_edit"] = self.corner_box
        row = QHBoxLayout()
        for name, text, tip in (("corner_reset", "計測した四隅に戻す", "手動調整をやめて、マーカーの位置（計測した四隅）に戻す"),
                                ("corner_save", "四隅を保存", "手動調整した四隅を計測結果として保存する（次の適用で使われる）")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, n=name: self.actionTriggered.emit(n))
            row.addWidget(b)
            self.buttons[name] = b
        v.addLayout(row)
        lay.addWidget(g)

        g = QGroupBox("確認の結果")
        v = QVBoxLayout(g)
        self.verdict_label = QLabel()
        self.verdict_label.setFont(QFont(self.font().family(), self.font().pointSize() + 3, QFont.Weight.Bold))
        self.verdict_detail = QLabel("")
        self.verdict_detail.setWordWrap(True)
        v.addWidget(self.verdict_label)
        v.addWidget(self.verdict_detail)
        lay.addWidget(g)
        self.set_verdict("")

        g = QGroupBox("ログ")
        v = QVBoxLayout(g)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        v.addWidget(self.log_view)
        lay.addWidget(g, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(side)
        scroll.setMinimumWidth(360)
        return scroll

    # ------------------------------------------------------------ 表示の更新（コントローラから呼ぶ）

    def set_state(self, state: State, *, perspective: bool, has_measurement: bool) -> None:
        acts = enabled_actions(state, perspective=perspective, has_measurement=has_measurement)
        for name in ACTIONS:
            if name in self.buttons:
                self.buttons[name].setEnabled(name in acts)
            if name in self.menu_actions:
                self.menu_actions[name].setEnabled(name in acts)
        self.perspective_menu.setEnabled("perspective_filter" in acts)
        for sp in self.crop_spins.values():
            sp.setEnabled("crop" in acts)
        self.aspect_box.setEnabled("crop" in acts)
        self.anchor_combo.setEnabled("layout" in acts)
        self.preview_btn.setText("プレビュー停止" if state == State.PREVIEWING else "プレビュー開始")
        self.preview_btn.setChecked(state == State.PREVIEWING)
        self.corner_editor.set_editable(state == State.EDITING_CORNERS)
        self.status_labels["state"].setText(LABELS[state])
        busy = state in (State.MEASURING, State.LAUNCHING, State.WORKING)
        self.progress.setVisible(busy)

    def set_status(self, **fields: str) -> None:
        for k, v in fields.items():
            self.status_labels[k].setText(v)

    def log(self, msg: str, level: str = "info") -> None:
        color = {"info": None, "warn": "#b07d00", "error": "#c5221f", "ok": "#1e8e3e"}[level]
        text = html.escape(msg)
        self.log_view.appendHtml(f'<span style="color:{color}">{text}</span>' if color else text)

    def set_verdict(self, verdict: str, detail: str = "") -> None:
        text, color = VERDICT_STYLE[verdict]
        self.verdict_label.setText(text)
        self.verdict_label.setStyleSheet(f"color: {color};")
        self.verdict_detail.setText(detail)

    def set_crop(self, rect: CropRect | None, frame_size: tuple[int, int] | None = None) -> None:
        """スピンボックスに値を入れる（cropEdited は出さない）。"""
        for sp in self.crop_spins.values():
            sp.blockSignals(True)
        if frame_size:
            w, h = frame_size
            self.crop_spins["x"].setRange(0, w - 16)
            self.crop_spins["y"].setRange(0, h - 16)
            self.crop_spins["w"].setRange(16, w)
            self.crop_spins["h"].setRange(16, h)
        if rect is not None:
            for k in ("x", "y", "w", "h"):
                self.crop_spins[k].setValue(getattr(rect, k))
            self._set_aspect(rect.w / rect.h if rect.h else None)
        for sp in self.crop_spins.values():
            sp.blockSignals(False)

    def crop(self) -> CropRect:
        return CropRect(*(self.crop_spins[k].value() for k in ("x", "y", "w", "h")))

    def _set_aspect(self, aspect: float | None) -> None:
        self._aspect = aspect
        self.aspect_label.setText(f"w/h = {aspect:.4f}" if aspect else "")

    def _on_aspect_toggled(self, on: bool) -> None:
        if on:    # 固定し直したときは、その時点の比を保つ
            w, h = self.crop_spins["w"].value(), self.crop_spins["h"].value()
            self._set_aspect(w / h if h else None)

    def _on_crop_spin(self, key: str) -> None:
        """縦横比を固定しているときは、w を変えたら h を、h を変えたら w を合わせる。"""
        if self.aspect_box.isChecked() and self._aspect and key in ("w", "h"):
            other = "h" if key == "w" else "w"
            sp, osp = self.crop_spins[key], self.crop_spins[other]
            val = sp.value()
            target = round(val / self._aspect) if key == "w" else round(val * self._aspect)
            clamped = min(max(target, osp.minimum()), osp.maximum())
            osp.blockSignals(True)
            osp.setValue(clamped)
            osp.blockSignals(False)
            if clamped != target:     # もう一方が範囲を超えた: 変えた側を比に合わせて戻す
                back = round(clamped * self._aspect) if key == "w" else round(clamped / self._aspect)
                sp.blockSignals(True)
                sp.setValue(back)
                sp.blockSignals(False)
        self.cropEdited.emit(self.crop())

    def set_anchor(self, anchor: str) -> None:
        self.anchor_combo.blockSignals(True)
        self.anchor_combo.setCurrentIndex(ANCHORS.index(anchor))
        self.anchor_combo.blockSignals(False)

    def show_tab(self, name: str) -> None:
        self.tabs.setCurrentIndex(TABS.index(name))

    def set_busy_message(self, text: str) -> None:
        self.statusBar().showMessage(text)

    def set_steps(self, items: list[tuple[str, str, str]]) -> None:
        """段階の表示（gui/state.py の steps の結果）。"""
        style = {"done": ("✓ ", "color:#1e8e3e;"), "current": ("▶ ", "background:#1a73e8;color:white;"),
                 "next": ("", "font-weight:bold;text-decoration:underline;"), "ng": ("✗ ", "color:#c5221f;font-weight:bold;"),
                 "optional": ("", "font-weight:bold;color:palette(mid);"), "todo": ("", "color:palette(mid);")}
        parts = []
        for _, label, kind in items:
            mark, css = style[kind]
            parts.append(f'<span style="{css}">&nbsp;{mark}{html.escape(label)}&nbsp;</span>')
        self.steps_label.setText(" → ".join(parts))
        self.step_items = items

    def set_undo_available(self, last: bool, start: bool) -> None:
        self.undo_actions["restore"].setEnabled(last)
        self.undo_actions["restore_start"].setEnabled(start)

    def closeEvent(self, event) -> None:
        if self.close_guard is not None and not self.close_guard():
            event.ignore()
            return
        self.closing.emit()
        super().closeEvent(event)
