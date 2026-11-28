"""プレビューの表示（docs/DESIGN_phase3.md 3章）。

PreviewView: 画像を縦横比を保って表示し、重ね書き（多角形・矩形・点・文字）、グリッド、バッジを描く。
CornerEditor: PreviewView に四隅のハンドル（ドラッグ・矢印キー）と拡大鏡を加える。

座標はすべて画像の画素座標（画素中心が整数）で持ち、表示のときだけウィジェットの座標に変換する。
表示の反転（set_flip）: OBS のシーンアイテムの反転（カメラを逆さに設置した場合の 180° など）に合わせて、画像と重ね書きを
反転して表示する。座標は反転前の画像の座標のまま（変換は to_widget / to_image だけで行う）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QSizePolicy, QWidget

GREEN = QColor(40, 200, 80)
RED = QColor(230, 60, 60)
YELLOW = QColor(240, 200, 40)
CYAN = QColor(60, 190, 230)
WHITE = QColor(255, 255, 255)


def to_qimage(img: np.ndarray) -> QImage:
    """BGR（OpenCV）または グレースケールの配列を QImage（コピー）にする。"""
    a = np.ascontiguousarray(img)
    if a.ndim == 2:
        return QImage(a.data, a.shape[1], a.shape[0], a.strides[0], QImage.Format.Format_Grayscale8).copy()
    rgb = np.ascontiguousarray(a[:, :, ::-1])
    return QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0], QImage.Format.Format_RGB888).copy()


@dataclass
class Overlay:
    kind: str                       # "poly" | "rect" | "points" | "text"
    points: list = field(default_factory=list)   # 画像座標 [(x, y), ...]。rect は [(x0, y0), (x1, y1)]
    color: QColor = field(default_factory=lambda: GREEN)
    width: float = 2.0
    text: str = ""


class PreviewView(QWidget):
    def __init__(self, parent=None, placeholder: str = "画像なし"):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 180)
        self.image: QImage | None = None
        self.overlays: list[Overlay] = []
        self.grid = False
        self.grid_divisions = 8
        self.badge = ""
        self.placeholder = placeholder
        self.flip = (False, False)          # 表示の反転（左右, 上下）
        self._shown: QImage | None = None   # 表示する画像（反転後）

    # ------------------------------------------------------------ データ

    def set_image(self, img) -> None:
        self.image = img if isinstance(img, QImage) or img is None else to_qimage(img)
        self._update_shown()

    def set_flip(self, horizontal: bool, vertical: bool) -> None:
        self.flip = (bool(horizontal), bool(vertical))
        self._update_shown()

    def _update_shown(self) -> None:
        img, (fx, fy) = self.image, self.flip
        if img is None or img.isNull() or not (fx or fy):
            self._shown = img
        else:
            self._shown = img.mirrored(fx, fy)
        self.update()

    def set_overlays(self, overlays: list[Overlay]) -> None:
        self.overlays = list(overlays)
        self.update()

    def set_grid(self, on: bool) -> None:
        self.grid = on
        self.update()

    def set_badge(self, text: str) -> None:
        self.badge = text
        self.update()

    # ------------------------------------------------------------ 座標

    def _fit(self) -> tuple[float, float, float]:
        """画像 → ウィジェットの拡大率とオフセット。"""
        if self.image is None or self.image.isNull():
            return 1.0, 0.0, 0.0
        iw, ih = self.image.width(), self.image.height()
        s = min(self.width() / iw, self.height() / ih)
        return s, (self.width() - iw * s) / 2, (self.height() - ih * s) / 2

    def to_display(self, x: float, y: float) -> tuple[float, float]:
        """画像の座標 → 表示（反転後）の画像の座標。画素中心の規約なので i → (W - 1) - i。逆変換も同じ式。"""
        if self.image is None:
            return x, y
        fx, fy = self.flip
        return ((self.image.width() - 1 - x) if fx else x), ((self.image.height() - 1 - y) if fy else y)

    def to_widget(self, x: float, y: float) -> QPointF:
        s, ox, oy = self._fit()
        x, y = self.to_display(x, y)
        return QPointF(ox + (x + 0.5) * s, oy + (y + 0.5) * s)

    def to_image(self, p: QPointF) -> tuple[float, float]:
        s, ox, oy = self._fit()
        return self.to_display((p.x() - ox) / s - 0.5, (p.y() - oy) / s - 0.5)

    def display_corner(self, i: int) -> int:
        """画像の四隅の番号（左上・右上・右下・左下）→ 画面で見える位置の番号。"""
        top, left = i in (0, 1), i in (0, 3)
        fx, fy = self.flip
        top, left = top != fy, left != fx
        return {(True, True): 0, (True, False): 1, (False, False): 2, (False, True): 3}[(top, left)]

    # ------------------------------------------------------------ 描画

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(32, 32, 36))
        if self.image is None or self.image.isNull():
            p.setPen(QColor(150, 150, 150))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.placeholder)
            return
        s, ox, oy = self._fit()
        target = QRectF(ox, oy, self.image.width() * s, self.image.height() * s)
        p.drawImage(target, self._shown)
        if self.grid:
            self._draw_grid(p, target)
        for o in self.overlays:
            self._draw_overlay(p, o)
        self.paint_extra(p)
        if self.badge:
            self._draw_badge(p, self.badge)

    def paint_extra(self, p: QPainter) -> None:
        """派生クラスの追加描画（ハンドルなど）。"""

    def _draw_grid(self, p: QPainter, r: QRectF) -> None:
        p.setPen(QPen(QColor(255, 255, 255, 90), 1, Qt.PenStyle.DashLine))
        n = self.grid_divisions
        for i in range(1, n):
            x = r.left() + r.width() * i / n
            y = r.top() + r.height() * i / n
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))

    def _draw_overlay(self, p: QPainter, o: Overlay) -> None:
        p.setPen(QPen(o.color, o.width))
        p.setBrush(Qt.BrushStyle.NoBrush)
        pts = [self.to_widget(x, y) for x, y in o.points]
        if o.kind == "poly" and len(pts) >= 2:
            p.drawPolygon(QPolygonF(pts))
        elif o.kind == "rect" and len(pts) == 2:
            p.drawRect(QRectF(pts[0], pts[1]))
        elif o.kind == "points":
            for q in pts:
                p.drawEllipse(q, 5, 5)
        if o.text and pts:
            p.setFont(QFont(self.font().family(), 10, QFont.Weight.Bold))
            p.drawText(pts[0] + QPointF(6, -6), o.text)

    def _draw_badge(self, p: QPainter, text: str) -> None:
        p.setFont(QFont(self.font().family(), 10, QFont.Weight.Bold))
        fm = p.fontMetrics()
        w, h = fm.horizontalAdvance(text) + 16, fm.height() + 8
        r = QRectF(self.width() - w - 8, 8, w, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 160))
        p.drawRoundedRect(r, 4, 4)
        p.setPen(WHITE)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)


class CornerEditor(PreviewView):
    """四隅（左上・右上・右下・左下）のハンドルをドラッグ・矢印キーで動かす。拡大鏡で角の付近を拡大する。"""

    cornersChanged = pyqtSignal(list)    # [(x, y)] × 4（画像座標）

    HANDLE_PX = 9
    MAG_PX = 180       # 拡大鏡の大きさ（ウィジェットの px）
    MAG_ZOOM = 8       # 拡大鏡の倍率（画像の 1px → 8px）

    def __init__(self, parent=None):
        super().__init__(parent, placeholder="計測時の画像がありません（計測すると表示されます）")
        self.corners: list[tuple[float, float]] = []
        self.rect_r: tuple[tuple[float, float], tuple[float, float]] | None = None   # 補正後に写る範囲（参考表示）
        self.active: int | None = None
        self.dragging = False
        self.editable = True
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

    def set_corners(self, corners) -> None:
        self.corners = [(float(x), float(y)) for x, y in corners]
        self.update()

    def set_editable(self, on: bool) -> None:
        self.editable = on
        if not on:
            self.active, self.dragging = None, False
        self.update()

    def _hit(self, pos: QPointF) -> int | None:
        for i, (x, y) in enumerate(self.corners):
            q = self.to_widget(x, y)
            if (q - pos).manhattanLength() <= self.HANDLE_PX * 2:
                return i
        return None

    def _move(self, i: int, x: float, y: float) -> None:
        if self.image is None:
            return
        x = min(max(x, -0.5), self.image.width() - 0.5)
        y = min(max(y, -0.5), self.image.height() - 0.5)
        self.corners[i] = (x, y)
        self.cornersChanged.emit(list(self.corners))
        self.update()

    def mousePressEvent(self, e) -> None:
        if not self.editable:
            return
        self.active = self._hit(e.position())
        self.dragging = self.active is not None
        self.setFocus()
        self.update()

    def mouseMoveEvent(self, e) -> None:
        if self.dragging and self.active is not None:
            self._move(self.active, *self.to_image(e.position()))
        elif self.editable:
            hit = self._hit(e.position())
            self.setCursor(Qt.CursorShape.CrossCursor if hit is not None else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, e) -> None:
        self.dragging = False
        self.update()

    def keyPressEvent(self, e) -> None:
        if not self.editable or self.active is None:
            return super().keyPressEvent(e)
        step = 10.0 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0
        d = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
             Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}.get(e.key())
        if d is None:
            if e.key() == Qt.Key.Key_Tab:
                self.active = (self.active + 1) % 4
                self.update()
                return
            return super().keyPressEvent(e)
        x, y = self.corners[self.active]
        fx, fy = self.flip                       # 矢印キーは画面で見える向きに動かす
        self._move(self.active, x + (-d[0] if fx else d[0]), y + (-d[1] if fy else d[1]))

    def focusNextPrevChild(self, nxt: bool) -> bool:   # Tab で角を切り替える
        return False if self.active is not None else super().focusNextPrevChild(nxt)

    def paint_extra(self, p: QPainter) -> None:
        if self.rect_r is not None:
            (x0, y0), (x1, y1) = self.rect_r
            p.setPen(QPen(CYAN, 1.5, Qt.PenStyle.DashLine))
            p.drawRect(QRectF(self.to_widget(x0, y0), self.to_widget(x1, y1)))
        if len(self.corners) == 4:
            pts = [self.to_widget(x, y) for x, y in self.corners]
            p.setPen(QPen(YELLOW, 2))
            p.drawPolygon(QPolygonF(pts))
            names = ("左上", "右上", "右下", "左下")
            for i, q in enumerate(pts):
                on = i == self.active
                p.setPen(QPen(WHITE if on else YELLOW, 2))
                p.setBrush(QColor(230, 60, 60, 200) if on else QColor(240, 200, 40, 120))
                p.drawEllipse(q, self.HANDLE_PX, self.HANDLE_PX)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawText(q + QPointF(self.HANDLE_PX + 3, -self.HANDLE_PX), names[self.display_corner(i)])
            if self.active is not None and self.image is not None:
                self._draw_magnifier(p, self.active)

    def _draw_magnifier(self, p: QPainter, i: int) -> None:
        x, y = self.corners[i]
        dx, dy = self.to_display(x, y)                  # 表示（反転後）の画像から切り出す
        half = self.MAG_PX / self.MAG_ZOOM / 2          # 画像の px
        src = QRectF(dx + 0.5 - half, dy + 0.5 - half, 2 * half, 2 * half)
        # 画面で見える角と反対側の隅に置く
        k = self.display_corner(i)
        right = k in (0, 3)
        bottom = k in (0, 1)
        dst = QRectF(self.width() - self.MAG_PX - 8 if right else 8,
                     self.height() - self.MAG_PX - 8 if bottom else 8, self.MAG_PX, self.MAG_PX)
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        p.fillRect(dst, QColor(0, 0, 0))
        p.drawImage(dst, self._shown, src)
        p.setPen(QPen(RED, 1))
        c = dst.center()
        p.drawLine(QPointF(dst.left(), c.y()), QPointF(dst.right(), c.y()))
        p.drawLine(QPointF(c.x(), dst.top()), QPointF(c.x(), dst.bottom()))
        p.setPen(QPen(WHITE, 2))
        p.drawRect(dst)
        p.drawText(dst.adjusted(4, 2, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                   f"{('左上', '右上', '右下', '左下')[k]}  ({x:.1f}, {y:.1f})  ×{self.MAG_ZOOM}")
        p.restore()
