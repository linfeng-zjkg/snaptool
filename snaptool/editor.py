"""截图标注编辑器：矩形、椭圆、箭头、画笔、马赛克、文字、翻译。"""
from __future__ import annotations

import copy
import math
from datetime import datetime

from PySide6.QtCore import QPoint, QPointF, QRect, QSettings, Qt, Signal, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from capture import virtual_rect

TOOLBAR_H = 62
COLORS = ["#ff3b30", "#ffcc00", "#34c759", "#007aff", "#ffffff", "#1c1c1e"]
AUTO_FINISH_MS = 1500   # 批注后空闲多久自动复制并退出
AUTO_INITIAL_MS = 5000  # 刚截图后给更长的操作时间
SESSION_KEY = "SnapTool"


class DragBar(QWidget):
    """工具栏容器，空白处可拖动窗口。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.editor = parent
        self._offset = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._offset = event.globalPosition().toPoint() - self.editor.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._offset is not None:
            self.editor.move(event.globalPosition().toPoint() - self._offset)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._offset = None


class InlineTextEdit(QLineEdit):
    def __init__(self, parent, on_done, size=20, color="#111111", initial="", on_move=None,
                 on_cancel=None):
        super().__init__(parent)
        self.on_done = on_done
        self.on_move = on_move
        self.on_cancel = on_cancel
        self._committed = False
        self._press_global = None
        self._press_pos = None
        self._moving = False
        font = QFont("Microsoft YaHei", size)
        font.setBold(True)
        self.setFont(font)
        c = QColor(color)
        is_light = c.red() + c.green() + c.blue() > 600
        bg = "rgba(20,20,22,235)" if is_light else "rgba(255,255,255,240)"
        self.setStyleSheet(
            f"QLineEdit {{ background: {bg}; border: 2px solid {color}; "
            f"border-radius: 3px; padding: 2px 4px; color: {color}; }}"
        )
        self.setText(initial)
        self.returnPressed.connect(self._commit)
        self.setFocus()

    def _commit(self):
        if self._committed:
            return
        self._committed = True
        text = self.text().strip()
        if text:
            self.on_done(text)
        self.deleteLater()

    def focusOutEvent(self, event):
        self._commit()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self._committed = True
            if self.on_cancel:
                self.on_cancel()
            self.deleteLater()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._press_pos = self.pos()
            self._moving = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (
            self._press_global is not None
            and event.buttons() & Qt.LeftButton
        ):
            delta = event.globalPosition().toPoint() - self._press_global
            if not self._moving and delta.manhattanLength() > 6:
                self._moving = True
                self.setCursor(Qt.ClosedHandCursor)
            if self._moving:
                self.move(self._press_pos + delta)
                if self.on_move:
                    self.on_move(self.pos())
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._moving:
            self._moving = False
            self._press_global = None
            self.unsetCursor()
            return
        self._press_global = None
        super().mouseReleaseEvent(event)


class AnnotationEditor(QWidget):
    translateRequested = Signal(QRect)  # 图片坐标下的选区
    translateAllRequested = Signal()    # 整图英文翻译成中文
    restartRequested = Signal()
    closedByUser = Signal()
    autoFinished = Signal()  # 空闲后已自动复制到剪贴板

    def __init__(self, image: QImage, origin: QPoint):
        super().__init__(
            None,
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.NoDropShadowWindowHint,
        )
        self.setWindowTitle("截图标注")
        self.base = image.copy()
        self.origin = origin
        self.shapes: list[dict] = []
        self.undo_stack: list[list[dict]] = []
        self.redo_stack: list[list[dict]] = []
        self.draft: dict | None = None
        self.tool = "rect"
        self.color = QColor(COLORS[0])
        self.pen_width = 3
        self.text_size = 20
        self._cache: QImage | None = None
        self._text_edit = None
        self.selected_text_index: int | None = None
        self._syncing_controls = False
        self._text_drag: dict | None = None

        # 空闲自动完成：截图/批注后暂停操作即自动复制并退出
        self._auto_pause = 0  # >0 时暂停计时（文字编辑、对话框、翻译中）
        self._pointer_down = False
        self._finishing = False
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.timeout.connect(self._auto_finish)

        desktop = virtual_rect()
        self.win_w = max(image.width(), 1050)
        self.win_h = image.height() + TOOLBAR_H
        self._place_window(desktop)
        # 图片左上角与窗口（即原屏幕选区）对齐，右侧空白仅用于容纳工具栏
        self.image_x = 0
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self._build_toolbar()
        # 小截图时按工具栏实际所需宽度扩展，避免按钮文字被压成“……”
        self._ensure_toolbar_width(desktop)

    def _place_window(self, desktop):
        x = min(max(self.origin.x(), desktop.left()), max(desktop.left(), desktop.right() - self.win_w))
        y = min(max(self.origin.y(), desktop.top()), max(desktop.top(), desktop.bottom() - self.win_h))
        self.setGeometry(x, y, self.win_w, self.win_h)

    def _ensure_toolbar_width(self, desktop):
        needed = self.toolbar_layout.sizeHint().width() + 16
        if needed > self.win_w:
            self.win_w = min(needed, desktop.width())
            self.toolbar_bar.resize(self.win_w, TOOLBAR_H)
            self._place_window(desktop)

    # ---------------- UI ----------------
    def _build_toolbar(self):
        bar = DragBar(self)
        bar.setGeometry(0, self.base.height(), self.win_w, TOOLBAR_H)
        bar.setStyleSheet("background: #1f2023; border-top: 1px solid #3a3b40;")
        self.toolbar_bar = bar

        row = QHBoxLayout(bar)
        row.setContentsMargins(8, 5, 8, 5)
        row.setSpacing(3)
        self.toolbar_layout = row

        tools = [
            ("矩形", "rect"),
            ("椭圆", "ellipse"),
            ("箭头", "arrow"),
            ("画笔", "pen"),
            ("马赛克", "mosaic"),
            ("文字", "text"),
            ("翻译", "translate"),
        ]
        self.tool_buttons = {}
        for label, key in tools:
            btn = QToolButton()
            btn.setText(label)
            btn.setCheckable(True)
            btn.setObjectName(key)
            btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            btn.clicked.connect(lambda checked=False, k=key: self.set_tool(k))
            row.addWidget(btn)
            self.tool_buttons[key] = btn

        row.addSpacing(8)
        label_color = QLabel("颜色")
        label_color.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        row.addWidget(label_color)
        self.color_buttons = []
        for c in COLORS:
            btn = QToolButton()
            btn.setFixedSize(20, 20)
            btn.setStyleSheet(
                f"QToolButton {{ background: {c}; border: 2px solid #555; border-radius: 4px; }}"
                f"QToolButton:checked {{ border: 2px solid #fff; }}"
            )
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked=False, col=c: self.set_color(col))
            row.addWidget(btn)
            self.color_buttons.append((c, btn))

        custom_color = QToolButton()
        custom_color.setText("更多")
        custom_color.setToolTip("自定义颜色（适用于画笔和文字）")
        custom_color.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        custom_color.clicked.connect(self.pick_color)
        row.addWidget(custom_color)

        row.addSpacing(8)
        self.width_buttons = []
        for w in (2, 4, 8):
            btn = QToolButton()
            btn.setText(str(w))
            btn.setCheckable(True)
            btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            btn.clicked.connect(lambda checked=False, ww=w: self.set_width(ww))
            row.addWidget(btn)
            self.width_buttons.append((w, btn))

        row.addSpacing(8)
        label_size = QLabel("字号")
        label_size.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        row.addWidget(label_size)
        self.size_combo = QComboBox()
        self.size_combo.setEditable(True)
        self.size_combo.addItems(["12", "16", "20", "24", "28", "32", "40", "48"])
        self.size_combo.setCurrentText("20")
        self.size_combo.setFixedWidth(58)
        self.size_combo.setToolTip("添加文字时的字号")
        self.size_combo.currentTextChanged.connect(self._on_size_changed)
        row.addWidget(self.size_combo)

        row.addSpacing(24)
        row.addStretch(1)
        for label, slot in [
            ("重截", lambda: self.restartRequested.emit()),
            ("撤销", self.undo),
            ("重做", self.redo),
            ("复制", self.copy_to_clipboard),
            ("保存", self.save),
            ("关闭", self.close_editor),
        ]:
            btn = QPushButton(label)
            btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            btn.clicked.connect(slot)
            row.addWidget(btn)

        self.setStyleSheet(
            """
            QToolButton, QPushButton {
                color: #e8e8e8; background: transparent; border: 1px solid transparent;
                border-radius: 4px; padding: 4px 8px; font: 13px 'Microsoft YaHei';
            }
            QToolButton:hover, QPushButton:hover { background: #34363c; }
            QToolButton:checked { background: #2f80ed; color: white; border-color: #5aa0f5; }
            QPushButton { background: #303237; border-color: #44464d; }
            """
        )
        self.set_tool("rect")
        self.set_color(COLORS[0])
        self.set_width(3)

    def set_tool(self, key):
        if key == "translate":
            # 点击“翻译”直接对整张截图做英译中，无需再框选；保持上一个标注工具
            self.translateAllRequested.emit()
            self._schedule_auto_finish()
            return
        self.tool = key
        for k, btn in self.tool_buttons.items():
            btn.setChecked(k == key)
        self._schedule_auto_finish()

    def set_color(self, col):
        self.color = QColor(col)
        for c, btn in self.color_buttons:
            btn.setChecked(c == col)
        if not self._syncing_controls and self._selected_text() is not None:
            self._selected_text()["color"] = QColor(col).name()
            self._invalidate()
        self._schedule_auto_finish()

    def set_width(self, w):
        self.pen_width = w
        for width, btn in self.width_buttons:
            btn.setChecked(width == w)
        self._schedule_auto_finish()

    def _on_size_changed(self, value):
        try:
            self.text_size = max(8, min(96, int(value)))
        except ValueError:
            return
        if not self._syncing_controls and self._selected_text() is not None:
            self._selected_text()["size"] = self.text_size
            self._invalidate()
        self._schedule_auto_finish()

    def _selected_text(self):
        i = self.selected_text_index
        if i is None or i < 0 or i >= len(self.shapes):
            return None
        shape = self.shapes[i]
        return shape if shape.get("type") == "text" else None

    def _text_bounds(self, shape):
        font = QFont("Microsoft YaHei", shape.get("size", self.text_size))
        font.setBold(True)
        fm = QFontMetrics(font)
        br = fm.boundingRect(0, 0, 1, 1, Qt.AlignLeft, shape["text"])
        return QRect(shape["pos"], br.size()).adjusted(-5, -3, 5, 3)

    def _hit_text(self, pos: QPoint):
        for i in range(len(self.shapes) - 1, -1, -1):
            shape = self.shapes[i]
            if shape.get("type") == "text" and self._text_bounds(shape).contains(pos):
                return i
        return None

    def _sync_controls_to_shape(self, index: int):
        shape = self.shapes[index]
        self._syncing_controls = True
        col = shape.get("color", "#111111")
        self.color = QColor(col)
        for c, btn in self.color_buttons:
            btn.setChecked(c == col)
        self.text_size = shape.get("size", self.text_size)
        self.size_combo.setCurrentText(str(self.text_size))
        self._syncing_controls = False

    def pick_color(self):
        self.pause_auto_finish()
        try:
            color = QColorDialog.getColor(self.color, self, "选择颜色")
        finally:
            self.resume_auto_finish()
        if color.isValid():
            self.set_color(color.name())
            for c, btn in self.color_buttons:
                btn.setChecked(False)

    # ---------------- 绘图 ----------------
    def _local_to_image(self, pos: QPoint) -> QPoint:
        return QPoint(pos.x() - self.image_x, pos.y())

    def _draft_to_shape(self, draft: dict | None = None) -> dict | None:
        d = draft if draft is not None else self.draft
        if not d:
            return None
        t = d["type"]
        s = {"type": t, "color": self.color.name(), "width": self.pen_width}
        if t in ("rect", "ellipse", "mosaic"):
            s["rect"] = QRect(d["start"], d["end"]).normalized()
            if t == "mosaic":
                s["block"] = 12
        elif t == "arrow":
            s["start"] = d["start"]
            s["end"] = d["end"]
        elif t == "pen":
            s["points"] = list(d["points"])
        return s

    @staticmethod
    def _apply_shape(img: QImage, shape: dict) -> QImage:
        t = shape["type"]
        if t in ("rect", "ellipse", "arrow", "pen", "text"):
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing, True)
            color = QColor(shape["color"])
            width = shape.get("width", 3)

            if t == "text":
                font = QFont("Microsoft YaHei", shape.get("size", max(12, 6 + width * 3)))
                font.setBold(True)
                p.setFont(font)
                fm = QFontMetrics(font)
                text = shape["text"]
                lines = text.split("\n")
                br = fm.boundingRect(0, 0, 1, 1, Qt.AlignLeft, text)
                bg_color = (
                    QColor(0, 0, 0, 190)
                    if color.red() + color.green() + color.blue() > 600
                    else QColor(255, 255, 255, 220)
                )
                rect = QRect(shape["pos"], br.size()).adjusted(-5, -3, 5, 3)
                p.fillRect(rect, bg_color)
                p.setPen(color)
                y = shape["pos"].y() + fm.ascent()
                for line in lines:
                    p.drawText(shape["pos"].x(), y, line)
                    y += fm.height()
            else:
                p.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.setBrush(Qt.NoBrush)
                if t == "rect":
                    p.drawRect(shape["rect"].adjusted(0, 0, -1, -1))
                elif t == "ellipse":
                    p.drawEllipse(shape["rect"].adjusted(0, 0, -1, -1))
                elif t == "pen":
                    pts = shape["points"]
                    for i in range(1, len(pts)):
                        p.drawLine(pts[i - 1], pts[i])
                elif t == "arrow":
                    start, end = QPointF(shape["start"]), QPointF(shape["end"])
                    p.drawLine(start, end)
                    ang = math.atan2(end.y() - start.y(), end.x() - start.x())
                    head = max(12, width * 4)
                    p1 = end - QPointF(
                        head * math.cos(ang - 0.42), head * math.sin(ang - 0.42)
                    )
                    p2 = end - QPointF(
                        head * math.cos(ang + 0.42), head * math.sin(ang + 0.42)
                    )
                    p.setPen(Qt.NoPen)
                    p.setBrush(QBrush(color))
                    p.drawPolygon(QPolygonF([end, p1, p2]))
            p.end()
            return img

        if t == "translate_block":
            r = shape["rect"].intersected(QRect(0, 0, img.width(), img.height()))
            if r.isEmpty():
                return img
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.fillRect(r, QColor(255, 255, 255, 255))
            p.setPen(QPen(QColor("#d32f2f"), 1))
            p.drawRect(r.adjusted(0, 0, -1, -1))
            text = shape["text"]
            inner = r.adjusted(4, 2, -4, -2)
            if inner.width() < 8 or inner.height() < 8:
                inner = r
            size = max(8, min(20, r.height() - 4))
            font = QFont("Microsoft YaHei", size)
            font.setBold(True)
            while size > 6:
                font = QFont("Microsoft YaHei", size)
                font.setBold(True)
                fm = QFontMetrics(font)
                if fm.boundingRect(inner, Qt.TextWordWrap, text).height() <= inner.height():
                    break
                size -= 1
            p.setFont(font)
            p.setPen(QColor("#202124"))
            p.drawText(
                inner,
                Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap,
                text,
            )
            p.end()
            return img

        if t == "mosaic":
            r = shape["rect"].intersected(QRect(0, 0, img.width(), img.height()))
            if r.isEmpty():
                return img
            block = max(4, shape.get("block", 12))
            sw = max(1, r.width() // block)
            sh = max(1, r.height() // block)
            small = img.copy(r).scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.FastTransformation)
            big = small.scaled(r.size(), Qt.IgnoreAspectRatio, Qt.FastTransformation)
            p = QPainter(img)
            p.drawImage(r, big)
            p.end()
        return img

    def render_all(self) -> QImage:
        if self._cache is None:
            img = QImage(self.base)
            for shape in self.shapes:
                img = self._apply_shape(img, shape)
            self._cache = img
        return QImage(self._cache)

    def _invalidate(self):
        self._cache = None
        self.update()

    # ---------------- 空闲自动完成 ----------------
    def _auto_ready(self) -> bool:
        return (
            self._auto_pause <= 0
            and not self._pointer_down
            and self._text_edit is None
            and self.isVisible()
        )

    def _schedule_auto_finish(self, delay: int | None = None):
        if self._finishing:
            return
        if not self._auto_ready():
            self._auto_timer.stop()
            return
        self._auto_timer.start(AUTO_FINISH_MS if delay is None else delay)

    def pause_auto_finish(self):
        """暂时挂起自动完成（文字编辑、弹窗、翻译等）。"""
        self._auto_pause += 1
        self._auto_timer.stop()

    def resume_auto_finish(self):
        """恢复自动完成计时。"""
        self._auto_pause = max(0, self._auto_pause - 1)
        if self._auto_pause == 0:
            self._schedule_auto_finish()

    def _auto_finish(self):
        if not self._auto_ready():
            return
        self._finishing = True
        try:
            self._commit_pending_text()
            QGuiApplication.clipboard().setImage(self.render_all())
            self.autoFinished.emit()
        finally:
            self._finishing = False
        self.close_editor()

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_auto_finish(AUTO_INITIAL_MS)

    # ---------------- 鼠标 / 键盘 ----------------
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        pos = self._local_to_image(event.position().toPoint())
        if pos.y() < 0 or pos.y() >= self.base.height() or pos.x() < 0 or pos.x() >= self.base.width():
            return
        self._pointer_down = True
        self.pause_auto_finish()
        hit = self._hit_text(pos)
        if hit is not None:
            self.selected_text_index = hit
            self._sync_controls_to_shape(hit)
            self._text_drag = {
                "index": hit,
                "start": QPoint(pos),
                "origin": QPoint(self.shapes[hit]["pos"]),
                "pushed": False,
                "moved": False,
            }
            self.update()
            return
        self.selected_text_index = None
        if self.tool == "text":
            self._open_text_input(pos)
            return
        self.draft = {"type": self.tool, "start": pos, "end": pos, "points": [pos]}
        self.update()

    def mouseDoubleClickEvent(self, event):
        self._text_drag = None
        if self._pointer_down:
            self._pointer_down = False
            self.resume_auto_finish()
        if event.button() != Qt.LeftButton:
            return
        pos = self._local_to_image(event.position().toPoint())
        hit = self._hit_text(pos)
        if hit is not None:
            self.selected_text_index = hit
            self._sync_controls_to_shape(hit)
            self._open_text_input(self.shapes[hit]["pos"], hit)
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        pos = self._local_to_image(event.position().toPoint())
        if self._text_drag is not None:
            d = self._text_drag
            delta = pos - d["start"]
            if not d["moved"] and delta.manhattanLength() < 4:
                return
            if not d["pushed"]:
                self._push_undo()
                d["pushed"] = True
            d["moved"] = True
            new_pos = QPoint(d["origin"]) + delta
            new_pos.setX(max(0, min(new_pos.x(), max(0, self.base.width() - 10))))
            new_pos.setY(max(0, min(new_pos.y(), max(0, self.base.height() - 10))))
            self.shapes[d["index"]]["pos"] = new_pos
            self._invalidate()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if not self.draft:
            if self._hit_text(pos) is not None:
                if self.cursor().shape() != Qt.OpenHandCursor:
                    self.setCursor(Qt.OpenHandCursor)
            elif self.cursor().shape() != Qt.ArrowCursor:
                self.unsetCursor()
            return
        self.draft["end"] = pos
        if self.draft["type"] == "pen":
            self.draft["points"].append(pos)
        self.update()

    def mouseReleaseEvent(self, event):
        if self._pointer_down:
            self._pointer_down = False
            self.resume_auto_finish()
        if self._text_drag is not None:
            self._text_drag = None
            self.unsetCursor()
            return
        if event.button() != Qt.LeftButton or not self.draft:
            return
        d = self.draft
        self.draft = None
        if d["type"] == "translate":
            rect = QRect(d["start"], d["end"]).normalized()
            if rect.width() >= 5 and rect.height() >= 5:
                self.translateRequested.emit(rect)
            self.update()
            return
        shape = self._draft_to_shape(d)
        if shape:
            if shape["type"] in ("rect", "ellipse", "mosaic"):
                if shape["rect"].width() < 3 or shape["rect"].height() < 3:
                    self.update()
                    return
            if shape["type"] == "arrow":
                if (shape["end"] - shape["start"]).manhattanLength() < 4:
                    self.update()
                    return
            self._push_undo()
            self.shapes.append(shape)
            self._invalidate()

    def _commit_pending_text(self):
        if self._text_edit is not None:
            try:
                self._text_edit._commit()
            except Exception:
                pass

    def _open_text_input(self, pos, index: int | None = None):
        # 先保存上一条正在编辑的文字，避免切换时丢失
        self._commit_pending_text()
        self.pause_auto_finish()
        existing = None
        if index is not None and 0 <= index < len(self.shapes):
            existing = self.shapes[index]
        color = existing.get("color", self.color.name()) if existing else self.color.name()
        size = existing.get("size", self.text_size) if existing else self.text_size
        initial = existing.get("text", "") if existing else ""
        current = {"pos": QPoint(existing["pos"]) if existing else QPoint(pos)}

        def on_move(widget_pos):
            p = QPoint(widget_pos.x() - self.image_x, widget_pos.y() + size // 2)
            p.setX(max(0, min(p.x(), max(0, self.base.width() - 20))))
            p.setY(max(0, min(p.y(), max(0, self.base.height() - 10))))
            current["pos"] = p
            if existing is not None:
                existing["pos"] = QPoint(p)
            self._invalidate()

        def done(text):
            self._push_undo()
            if existing is not None:
                existing["text"] = text
                existing["pos"] = QPoint(current["pos"])
                self.selected_text_index = index
            else:
                self.shapes.append(
                    {
                        "type": "text",
                        "pos": QPoint(current["pos"]),
                        "text": text,
                        "color": color,
                        "width": self.pen_width,
                        "size": size,
                    }
                )
                self.selected_text_index = len(self.shapes) - 1
            self._text_edit = None
            self._invalidate()
            self.resume_auto_finish()

        def cancel():
            if self._text_edit is not None:
                self._text_edit = None
            self.resume_auto_finish()

        self._text_edit = InlineTextEdit(self, done, size, color, initial, on_move, cancel)
        self._text_edit.move(self.image_x + current["pos"].x(), max(0, current["pos"].y() - size // 2))
        self._text_edit.resize(260, max(30, size + 14))
        self._text_edit.show()
        self.activateWindow()
        self._text_edit.setFocus()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self._selected_text() is not None:
            self._push_undo()
            del self.shapes[self.selected_text_index]
            self.selected_text_index = None
            self._invalidate()
            self._schedule_auto_finish()
            return
        mods = event.modifiers()
        if mods & Qt.ControlModifier:
            if event.key() == Qt.Key_Z:
                self.redo() if mods & Qt.ShiftModifier else self.undo()
                return
            if event.key() == Qt.Key_Y:
                self.redo()
                return
            if event.key() == Qt.Key_C:
                self.copy_to_clipboard()
                return
            if event.key() == Qt.Key_S:
                self.save()
                return
        if event.key() == Qt.Key_Escape:
            self.close_editor()
        else:
            super().keyPressEvent(event)

    # ---------------- 操作 ----------------
    def _push_undo(self):
        self.undo_stack.append(copy.deepcopy(self.shapes))
        self.redo_stack.clear()

    def undo(self):
        if not self.undo_stack:
            return
        self.redo_stack.append(copy.deepcopy(self.shapes))
        self.shapes = self.undo_stack.pop()
        self.selected_text_index = None
        self._invalidate()
        self._schedule_auto_finish()

    def redo(self):
        if not self.redo_stack:
            return
        self.undo_stack.append(copy.deepcopy(self.shapes))
        self.shapes = self.redo_stack.pop()
        self.selected_text_index = None
        self._invalidate()
        self._schedule_auto_finish()

    def add_translation_block(self, rect: QRect, text: str):
        """用白底覆盖原文区域，并在原位置绘制译文。"""
        self._push_undo()
        self.shapes.append(
            {
                "type": "translate_block",
                "rect": QRect(rect),
                "text": text,
            }
        )
        self.set_tool("rect")
        self._invalidate()
        self._schedule_auto_finish()

    def translate_all(self, blocks: list[tuple[tuple[int, int, int, int], str, str]]):
        """把整图识别出的英文逐处覆盖为中文译文。"""
        if not blocks:
            return
        self._push_undo()
        for (x1, y1, x2, y2), original, translated in blocks:
            self.shapes.append(
                {
                    "type": "translate_block",
                    "rect": QRect(x1, y1, x2 - x1, y2 - y1),
                    "text": translated,
                }
            )
        self._invalidate()
        self._schedule_auto_finish()

    def add_translation_text(self, pos: QPoint, text: str):
        self._push_undo()
        self.shapes.append(
            {
                "type": "text",
                "pos": pos,
                "text": text,
                "color": "#d32f2f",
                "width": max(4, self.pen_width),
                "size": self.text_size,
            }
        )
        self.set_tool("rect")
        self._invalidate()
        self._schedule_auto_finish()

    def copy_to_clipboard(self):
        QGuiApplication.clipboard().setImage(self.render_all())
        self.close_editor()

    def save(self):
        default = "截图_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".png"
        self.pause_auto_finish()
        try:
            path, _ = QFileDialog.getSaveFileName(
                self, "保存截图", default, "PNG 图片 (*.png);;JPEG 图片 (*.jpg)"
            )
        finally:
            self.resume_auto_finish()
        if not path:
            return
        ok = self.render_all().save(path)
        if not ok:
            QMessageBox.warning(self, "保存失败", "无法写入文件：" + path)
            return
        # 保存成功后自动退出，无需再点“关闭”
        self.close_editor()

    def close_editor(self):
        self._auto_timer.stop()
        self.close()

    def closeEvent(self, event):
        self._auto_timer.stop()
        self.closedByUser.emit()
        super().closeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#202124"))
        img = self.render_all()
        draft = self._draft_to_shape() if self.draft else None
        if draft and draft["type"] != "translate":
            img = self._apply_shape(QImage(img), draft)
        p.drawImage(self.image_x, 0, img)
        p.setPen(QPen(QColor("#55565c"), 1))
        p.drawRect(self.image_x, 0, self.base.width(), self.base.height())
        if self.draft and self.draft["type"] == "translate":
            r = QRect(self.draft["start"], self.draft["end"]).normalized()
            p.setPen(QPen(QColor("#2f80ed"), 1, Qt.DashLine))
            p.drawRect(self.image_x + r.x(), r.y(), r.width(), r.height())
        selected = self._selected_text()
        if selected is not None:
            r = self._text_bounds(selected)
            p.setPen(QPen(QColor("#2f80ed"), 2, Qt.DashLine))
            p.drawRect(self.image_x + r.x(), r.y(), r.width(), r.height())
        p.end()
