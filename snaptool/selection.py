"""全屏半透明选区窗口：拖框选取需要截图的区域。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget


class SelectWindow(QWidget):
    captured = Signal(QRect)  # 全局坐标下的选区

    def __init__(self, full_image, desktop_rect: QRect):
        super().__init__(
            None,
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setCursor(Qt.CrossCursor)
        self.full_image = full_image
        self.desktop_rect = desktop_rect
        self.setGeometry(desktop_rect)
        self.origin = desktop_rect.topLeft()
        self.start = QPoint()
        self.end = QPoint()
        self.dragging = False
        self.setWindowTitle("选择截图区域")

    def _global_to_local(self, gpos: QPoint) -> QPoint:
        return gpos - self.origin

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.dragging = True
            self.start = self._global_to_local(QCursor.pos())
            self.end = QPoint(self.start)
            self.update()

    def mouseMoveEvent(self, event):
        if self.dragging:
            self.end = self._global_to_local(QCursor.pos())
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or not self.dragging:
            return
        self.dragging = False
        rect = QRect(self.start, self.end).normalized()
        if rect.width() < 4 or rect.height() < 4:
            self.close()
            return
        self.hide()
        self.captured.emit(QRect(rect.topLeft() + self.origin, rect.size()))
        self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        # 压暗整屏；选区内用 Source 模式覆盖，确保完全明亮
        painter.fillRect(self.rect(), QColor(0, 0, 0, 170))
        rect = QRect(self.start, self.end).normalized()
        if rect.width() > 0 and rect.height() > 0:
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            painter.drawImage(rect, self.full_image, rect)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(255, 255, 255, 230), 1, Qt.SolidLine))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            painter.setPen(QPen(QColor("#2f80ed"), 2, Qt.DashLine))
            painter.drawRect(rect.adjusted(1, 1, -2, -2))

            label = f"{rect.width()} × {rect.height()}"
            font = QFont("Microsoft YaHei", 10)
            font.setBold(True)
            painter.setFont(font)
            fm = QFontMetrics(font)
            tw = fm.horizontalAdvance(label) + 14
            th = fm.height() + 8
            tx = rect.x()
            ty = rect.y() - th - 4
            if ty < 0:
                ty = rect.bottom() + 4
            painter.fillRect(tx, ty, tw, th, QColor(30, 30, 30, 220))
            painter.setPen(QColor("white"))
            painter.drawText(tx + 7, ty + fm.ascent() + 3, label)
        painter.end()
