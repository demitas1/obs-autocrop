"""画面のモック（段階 3-1、docs/DESIGN_phase3.md 8章）。機能なしでデザインと操作の流れをレビューする。

OBS・カメラ・設定ファイルには一切触れない。状態ファイルは読むだけ（画像と最新の計測結果があれば使う）。
本物の Controller（段階 3-3）と同じく MainWindow のシグナルを受け、表示を更新する。
"""

from __future__ import annotations

import glob
import json
import random
from pathlib import Path

import cv2
import numpy as np
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QCheckBox, QComboBox, QInputDialog, QLabel, QMessageBox, QToolBar

from obs_autocrop.gui import dialogs
from obs_autocrop.gui.main_window import MainWindow
from obs_autocrop.gui.preview import CYAN, GREEN, RED, YELLOW, Overlay
from obs_autocrop.gui.state import LABELS, State
from obs_autocrop.models import CropRect


# ---------------------------------------------------------------- 画像（実機の画像がなければ合成）

def synthetic_frame(w: int = 1920, h: int = 1080) -> tuple[np.ndarray, list]:
    """台形に写った対象面とマーカーの合成画像と、外側の四隅。"""
    from obs_autocrop.vision.markers import get_dictionary, make_spec, marker_tile
    pw, ph = 1200, 680
    plane = np.full((ph + 120, pw + 120), 245, np.uint8)
    plane[60:60 + ph, 60:60 + pw] = 70
    d = get_dictionary()
    spec = make_spec(d, 8, 1, 300)
    for i, (x, y) in enumerate([(60, 60), (60 + pw - 94, 60), (60 + pw - 94, 60 + ph - 94), (60, 60 + ph - 94)]):
        t = cv2.resize(marker_tile(d, i, spec), (94, 94), interpolation=cv2.INTER_NEAREST)
        plane[y:y + 94, x:x + 94] = t
    src = np.float32([[60, 60], [60 + pw, 60], [60 + pw, 60 + ph], [60, 60 + ph]])
    dst = np.float32([[420, 160], [1500, 200], [1620, 930], [300, 900]])
    g = cv2.getPerspectiveTransform(src, dst)
    img = cv2.warpPerspective(plane, g, (w, h), borderValue=150)
    img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    return img, dst.tolist()


class MockData:
    """表示に使う画像と数値。状態ディレクトリにあれば実機のものを使う。"""

    def __init__(self, state_dir: Path):
        self.source = "合成画像"
        rec = None
        last = state_dir / "last_measurement.json"
        if last.exists():
            try:
                rec = json.loads(last.read_text())
            except (OSError, ValueError):
                rec = None
        frame = self._latest(state_dir, "*-measure.jpg")
        sim = self._latest(state_dir, "*-rectified-sim.jpg")
        if frame is not None and rec is not None:
            self.source = f"実機の画像（{state_dir}）"
            self.frame = frame
            self.sim = sim if sim is not None else frame
            pos = rec["markers"]["positions"]
            self.quad = [tuple(rec["markers"]["corners"][str(pos[p])])
                         for p in ("top-left", "top-right", "bottom-right", "bottom-left")]
            b = rec["bbox"]
            self.bbox = CropRect(b["x"], b["y"], b["w"], b["h"])
            r = (rec.get("perspective") or {}).get("rect") or b
            self.rect = CropRect(r["x"], r["y"], r["w"], r["h"])
            self.timestamp = rec.get("timestamp", "")
        else:
            self.frame, self.quad = synthetic_frame()
            self.sim = self.frame
            xs, ys = [p[0] for p in self.quad], [p[1] for p in self.quad]
            self.bbox = CropRect(int(min(xs)), int(min(ys)), int(max(xs) - min(xs)), int(max(ys) - min(ys)))
            self.rect = CropRect(300, 160, 1320, 750)
            self.timestamp = "2026-11-28T10:00:00"
        self.frame_size = (self.frame.shape[1], self.frame.shape[0])

    @staticmethod
    def _latest(d: Path, pattern: str):
        files = sorted(glob.glob(str(d / "images" / pattern)))
        return cv2.imread(files[-1]) if files else None

    def small(self, img: np.ndarray, width: int = 960) -> np.ndarray:
        s = width / img.shape[1]
        return cv2.resize(img, (width, int(img.shape[0] * s)), interpolation=cv2.INTER_AREA)


# ---------------------------------------------------------------- モックのコントローラ

class MockController:
    def __init__(self, win: MainWindow, state_dir: Path):
        self.win = win
        self.data = MockData(state_dir)
        self.policy = dialogs.ConfirmPolicy()
        self.state = State.IDLE
        self.prev_state = State.IDLE
        self.perspective = True
        self.has_measurement = False
        self.anchor = "top-center"
        self.verdicts = ["OK", "OK_SCALED", "NG"]
        self.live = QTimer()
        self.live.setInterval(200)
        self.live.timeout.connect(self._live_tick)
        self.crop_timer = QTimer()
        self.crop_timer.setSingleShot(True)
        self.crop_timer.setInterval(100)
        self.crop_timer.timeout.connect(lambda: self.win.log(f"（モック）クロップを適用: {self.win.crop()}"))
        self._build_toolbar()
        win.actionTriggered.connect(self.on_action)
        win.cropEdited.connect(self.on_crop)
        win.cornersEdited.connect(self.on_corners)
        win.anchorChanged.connect(self.on_anchor)
        win.cornerEditToggled.connect(self.on_corner_toggle)
        win.set_anchor(self.anchor)
        win.set_crop(None, self.data.frame_size)
        win.set_status(mode="台形補正（perspective）", camera="/dev/video0  3840×2160 MJPG（モック）",
                       obs="終了中（モック）", measurement="なし", layout=dialogs_anchor(self.anchor))
        win.log(f"画面のモックです。OBS・カメラには触れません。画像: {self.data.source}")
        win.log("上のツールバー（モック専用）で状態を切り替えると、押せるボタンが変わります。")
        self.set_state(State.IDLE)

    # ------------------------------------------------------------ モック専用のツールバー

    def _build_toolbar(self) -> None:
        tb = QToolBar("モック")
        tb.setMovable(False)
        tb.addWidget(QLabel(" モック: 状態 "))
        self.state_combo = QComboBox()
        for s in State:
            self.state_combo.addItem(f"{LABELS[s]}（{s.value}）", s)
        self.state_combo.currentIndexChanged.connect(lambda _: self.set_state(self.state_combo.currentData()))
        tb.addWidget(self.state_combo)
        self.persp_box = QCheckBox("台形補正")
        self.persp_box.setChecked(True)
        self.persp_box.toggled.connect(self._toggle_perspective)
        tb.addWidget(self.persp_box)
        self.meas_box = QCheckBox("計測結果あり")
        self.meas_box.toggled.connect(self._toggle_measurement)
        tb.addWidget(self.meas_box)
        tb.addSeparator()
        tb.addAction("エラーの例", self.demo_error)
        tb.addAction("確認の省略を元に戻す", self._reset_policy)
        self.win.addToolBar(tb)

    def _toggle_perspective(self, on: bool) -> None:
        self.perspective = on
        self.win.set_status(mode="台形補正（perspective）" if on else "補正なし（bbox）")
        self.set_state(self.state)

    def _toggle_measurement(self, on: bool) -> None:
        self.has_measurement = on
        if on:
            self._show_measured()
        self.set_state(self.state)

    def _reset_policy(self) -> None:
        self.policy.reset()
        self.win.log("確認の省略を元に戻しました")

    # ------------------------------------------------------------ 状態

    def set_state(self, state: State) -> None:
        if state != State.ERROR:
            self.prev_state = self.state if self.state != State.ERROR else self.prev_state
        self.state = state
        self.state_combo.blockSignals(True)
        self.state_combo.setCurrentIndex(list(State).index(state))
        self.state_combo.blockSignals(False)
        self.meas_box.blockSignals(True)
        self.meas_box.setChecked(self.has_measurement)
        self.meas_box.blockSignals(False)
        self.win.set_state(state, perspective=self.perspective, has_measurement=self.has_measurement)
        if state == State.PREVIEWING:
            self.live.start()
            self.win.show_tab("camera")
        else:
            self.live.stop()
            self.win.camera_view.set_badge("")
        if state in (State.CONNECTED, State.EDITING_CORNERS, State.WORKING):
            self._show_obs()
            self.win.set_status(obs="接続済み（OBS 32.2.0、Studio モード）")
        elif state in (State.IDLE, State.PREVIEWING, State.MEASURED):
            self.win.set_status(obs="終了中")

    def later(self, ms: int, fn) -> None:
        QTimer.singleShot(ms, fn)

    def busy(self, state: State, text: str, ms: int, done) -> None:
        self.set_state(state)
        self.win.set_busy_message(text)

        def finish():
            self.win.set_busy_message("")
            done()
        self.later(ms, finish)

    # ------------------------------------------------------------ 表示

    def _live_tick(self) -> None:
        img = self.data.small(self.data.frame)
        noise = np.random.default_rng().integers(-6, 7, img.shape, dtype=np.int16)
        img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
        self.win.camera_view.set_image(img)
        s = img.shape[1] / self.data.frame_size[0]
        quad = [(x * s, y * s) for x, y in self.data.quad]
        self.win.camera_view.set_overlays(
            [Overlay("points", [q], GREEN, 2, f"ID {i}") for i, q in enumerate(quad)])
        self.win.camera_view.set_badge("ライブ 5fps（モック）  マーカー 4/4")

    def _show_measured(self) -> None:
        img = self.data.small(self.data.frame)
        s = img.shape[1] / self.data.frame_size[0]
        b = self.data.bbox
        self.win.measured_view.set_image(img)
        self.win.measured_view.set_overlays([
            Overlay("poly", [(x * s, y * s) for x, y in self.data.quad], YELLOW, 2, "外側の四隅"),
            Overlay("rect", [(b.x * s, b.y * s), ((b.x + b.w) * s, (b.y + b.h) * s)], GREEN, 2, "外接矩形（補正なし）"),
        ])
        self.win.measured_view.set_badge(f"計測 {self.data.timestamp}")
        self.win.corner_editor.set_image(self.data.frame)
        self.win.corner_editor.set_corners(self.data.quad)
        r = self.data.rect
        self.win.corner_editor.rect_r = ((r.x, r.y), (r.x + r.w, r.y + r.h))
        self.win.set_crop(self.data.rect if self.perspective else self.data.bbox, self.data.frame_size)
        self.win.set_status(measurement=f"{self.data.timestamp}  R {r.w}×{r.h}")

    def _show_obs(self) -> None:
        c = self.win.crop()
        img = self.data.sim
        if c.w > 16 and c.h > 16:
            img = img[c.y:c.y + c.h, c.x:c.x + c.w]
        if img.size:
            self.win.obs_view.set_image(self.data.small(img, 960))
        self.win.obs_info.setText(f"OBS の出力（クロップ後 {c.w}×{c.h}）  3fps（モック）")

    # ------------------------------------------------------------ 操作

    def ask(self, kind, title, message, detail="", ok="実行") -> bool:
        ok_ = dialogs.ask(self.win, self.policy, kind, title, message, detail, ok)
        if not ok_:
            self.win.log(f"{title}: キャンセルしました", "warn")
        return ok_

    def on_action(self, name: str) -> None:
        w = self.win
        if name == "preview":
            self.set_state(State.IDLE if self.state == State.PREVIEWING else State.PREVIEWING)
            w.log("カメラのプレビューを" + ("開始しました" if self.state == State.PREVIEWING else "止めました"))
        elif name == "measure":
            w.log("計測を始めます（プレビューを止めてカメラを解放）")
            self.busy(State.MEASURING, "計測中…（10 フレーム）", 2000, self._measured)
        elif name == "launch_obs":
            if self.ask("launch_obs", "OBS の起動", "OBS を起動します。", "起動後、接続できるまで待ちます。", "起動"):
                self.busy(State.LAUNCHING, "OBS の起動を待っています…", 2000, self._connected)
        elif name == "apply":
            if self.ask("apply", "適用", "OBS の射影補正・クロップ・配置を変更します。",
                        "適用前の状態は保存し、「元に戻す」で戻せます。整合チェックで Crop/Pad を一瞬外します。", "適用"):
                self.busy(State.WORKING, "適用中…", 1000, self._applied)
        elif name == "verify":
            if self.ask("verify", "確認（verify）", "Crop/Pad を数秒外して原寸で撮影し、マーカーを再検出します。",
                        "その間、出力（プレビュー・プログラム）にクロップ前の映像が映ります。配信・録画中は実行できません。", "確認"):
                back = self.state
                self.busy(State.WORKING, "確認中…", 1500, lambda: self._verified(back))
        elif name == "layout":
            w.log(f"配置しました（{self.anchor}）: (407, 0)–(3432, 2160)（モック）")
            if self.ask("transition", "トランジション", "Studio モードです。配置をプログラムにも反映するためトランジションを実行しますか。",
                        "実行しない場合はプレビューにのみ反映されます。", "トランジション"):
                w.log("トランジションしました（モック）")
        elif name in ("restore", "restore_pick", "restore_start"):
            path = "~/.local/state/obs-autocrop/snapshots/20261128-101500-000.json"
            if name == "restore_pick":
                items = [path, path.replace("101500", "094012"), path.replace("101500", "090130")]
                path, ok = QInputDialog.getItem(w, "元に戻す", "スナップショット（新しい順）", items, 0, False)
                if not ok:
                    return
            if self.ask("restore", "元に戻す", f"{path} の状態に戻します。",
                        "射影補正（行列・有効状態）、Crop/Pad、シーンアイテムの配置をまとめて戻します。", "戻す"):
                w.log(f"戻しました: 射影補正、クロップ、配置（{path}）")
        elif name == "crop_reset":
            w.set_crop(self.data.rect if self.perspective else self.data.bbox)
            w.log("計測値に戻しました")
            self._show_obs()
        elif name in ("corner_reset", "corner_save"):
            w.log({"corner_reset": "計測した四隅に戻しました（モック）",
                   "corner_save": "四隅を保存しました（モック）"}[name], "ok")
        elif name == "crop_save":
            w.log(f"保存しました（モック）: {w.crop()}（次の適用で使われます）", "ok")
        elif name == "markers":
            dlg = dialogs.MarkersDialog(w, "~/.local/state/obs-autocrop/markers")
            if dlg.exec():
                w.log(f"マーカーを作成しました（モック。ファイルは作りません）: {dlg.size_mm.value():g}mm、{dlg.dpi.value()}dpi")
        elif name == "scene_write":
            changes = [("device_id", "/dev/video2", "/dev/video0"), ("resolution", "-1", "3840×2160")]
            dlg = dialogs.SceneWriteDialog(w, changes, "~/.config/obs-studio/basic/scenes/Untitled.json")
            if dlg.exec() and self.ask("scene_write", "シーンファイルの書き込み", "シーンファイルを書き換えます。",
                                       "バックアップを取ってから書き込みます。", "書き込む"):
                w.log("書き込みました（モック。ファイルは変更しません）")
        elif name.startswith("perspective_"):
            what = {"perspective_install": "追加", "perspective_reinstall": "作り直し", "perspective_remove": "削除"}[name]
            if self.ask("perspective_filter", "射影補正のフィルタ", f"射影補正のフィルタを{what}します。",
                        "シーンコレクションが変わります。", what):
                w.log(f"射影補正のフィルタを{what}しました（モック）")
        elif name == "open_state_dir":
            QMessageBox.information(w, "状態ファイルの場所", "~/.local/state/obs-autocrop/\n"
                                    "（計測結果、履歴、スナップショット、画像、ログ）")
        elif name == "help":
            QMessageBox.information(w, "使い方", "docs/manual-test-gui.md（GUI の手順）を参照してください（モック）。")

    def _measured(self) -> None:
        self.has_measurement = True
        self._show_measured()
        self.set_state(State.MEASURED)
        self.win.show_tab("measured")
        b, r = self.data.bbox, self.data.rect
        self.win.log("計測しました（モック）", "ok")
        self.win.log(f"  補正なし（外接矩形）: x={b.x} y={b.y} w={b.w} h={b.h}")
        self.win.log(f"  台形補正: R x={r.x} y={r.y} w={r.w} h={r.h}  縦横比 0.71360（markers、推定の残差 0.46%）")
        self.win.log("  予測（補正後に再検出）: 四隅のずれ 最大 0.246px（OK）")

    def _connected(self) -> None:
        self.set_state(State.CONNECTED)
        self.win.show_tab("obs")
        self.win.log("OBS に接続しました（モック）。ソースのサイズ 2142×1529", "ok")

    def _applied(self) -> None:
        self.set_state(State.CONNECTED)
        self.win.show_tab("obs")
        c = self.win.crop()
        self.win.log(f"適用しました（モック）: クロップ x={c.x} y={c.y} w={c.w} h={c.h} → ソースサイズ {c.w}×{c.h} OK", "ok")

    def _verified(self, back: State) -> None:
        v = self.verdicts[0]
        self.verdicts.append(self.verdicts.pop(0))
        detail = {"OK": "四隅のずれ 最大 0.42px  倍率 0.99990  残差 0.36px",
                  "OK_SCALED": "四隅のずれ 最大 2.18px  倍率 1.00226（オートフォーカス）  残差 1.71px",
                  "NG": "四隅のずれ 最大 6.40px  残差 4.10px。計測し直すか、設置を確認してください"}[v]
        self.win.set_verdict(v, detail + "\n角ごとのずれ: (-1.2, -0.9)  (-1.2, +2.2)  (-0.8, -0.0)  (-0.4, +0.1)")
        self.win.log(f"確認: {v}（{detail}）", {"OK": "ok", "OK_SCALED": "warn", "NG": "error"}[v])
        self.set_state(back if back != State.WORKING else State.CONNECTED)

    def on_crop(self, rect: CropRect) -> None:
        self.crop_timer.start()      # 100ms のデバウンス
        self._show_obs()

    def on_corners(self, corners: list) -> None:
        xs, ys = [p[0] for p in corners], [p[1] for p in corners]
        self.win.corner_editor.rect_r = ((min(xs), min(ys)), (max(xs), max(ys)))
        self.win.set_busy_message(f"四隅: " + "  ".join(f"({x:.0f}, {y:.0f})" for x, y in corners)
                                  + "（モック: 行列は計算しません）")

    def on_anchor(self, anchor: str) -> None:
        self.anchor = anchor
        self.win.set_status(layout=dialogs_anchor(anchor))

    def on_corner_toggle(self, on: bool) -> None:
        if on:
            self.set_state(State.EDITING_CORNERS)
            self.win.show_tab("corners")
            self.win.log("台形補正の手動調整を始めました（四隅をドラッグ、または角を選んで矢印キー）")
        elif self.state == State.EDITING_CORNERS:
            self.set_state(State.CONNECTED)
            self.win.log("台形補正の手動調整を終えました")

    def demo_error(self) -> None:
        self.set_state(State.ERROR)
        self.win.log("整合チェックに失敗しました（モック）", "error")
        dialogs.show_error(self.win, 4, "フィルタの順序: 'Perspective' が先頭にありません\n"
                           "ソースの device_id '/dev/video2' が計測したカメラ /dev/video0 と一致しません",
                           "OBS の設定を確認してから、もう一度「適用」してください。")
        self.set_state(self.prev_state)


def dialogs_anchor(anchor: str) -> str:
    from obs_autocrop.gui.main_window import ANCHOR_LABELS
    return ANCHOR_LABELS.get(anchor, anchor)
