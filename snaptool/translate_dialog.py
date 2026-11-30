"""翻译结果浮层。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class TranslateResultDialog(QWidget):
    pasteRequested = Signal(str)
    exportRequested = Signal(str)
    switchDirection = Signal()
    closed = Signal()

    def __init__(self, original: str, translated: str, target: str, note: str = "",
                 show_paste: bool = True):
        super().__init__(
            None,
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.NoDropShadowWindowHint,
        )
        self.setWindowTitle("翻译结果")
        self.setFixedSize(460, 430)
        self.setStyleSheet(
            """
            QWidget { background: #25262b; color: #e8e8e8; font-family: 'Microsoft YaHei'; }
            QLabel#title { font-size: 14px; font-weight: bold; color: #7ab8ff; padding: 8px 12px;
                           background: #1f2023; border-bottom: 1px solid #3a3b40; }
            QLabel { font-size: 12px; color: #9a9ca5; }
            QPlainTextEdit { background: #1b1c20; color: #e8e8e8; border: 1px solid #3a3b40;
                             border-radius: 4px; padding: 6px; font-size: 13px; }
            QPushButton { background: #303237; color: #e8e8e8; border: 1px solid #44464d;
                          border-radius: 4px; padding: 6px 10px; font-size: 12px; }
            QPushButton:hover { background: #3b3d44; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 0, 10, 10)
        root.setSpacing(6)

        self.title = QLabel("识别结果")
        self.title.setObjectName("title")
        root.addWidget(self.title)

        root.addWidget(QLabel("原文："))
        self.original = QPlainTextEdit(original)
        self.original.setReadOnly(True)
        self.original.setFixedHeight(110)
        root.addWidget(self.original)

        self.target_label = QLabel("译文：英 → 中" if target == "zh-CN" else "译文：中 → 英")
        root.addWidget(self.target_label)
        self.translated = QPlainTextEdit(translated)
        self.translated.setFixedHeight(130)
        root.addWidget(self.translated)

        if note:
            note_label = QLabel(note)
            note_label.setStyleSheet("color: #ffb74d;")
            note_label.setWordWrap(True)
            root.addWidget(note_label)

        btn_row = QVBoxLayout()
        row1 = QHBoxLayout()
        actions = [("切换方向", self._switch), ("复制译文", self._copy)]
        if show_paste:
            actions.append(("贴到截图", self._paste))
        actions.append(("关闭", self.close))
        for text, slot in actions:
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            row1.addWidget(btn)
        btn_row.addLayout(row1)

        row2 = QHBoxLayout()
        export_label = "保存译文图片（覆盖原文）" if show_paste else "保存译文图片"
        export_btn = QPushButton(export_label)
        export_btn.clicked.connect(self._export)
        row2.addWidget(export_btn)
        btn_row.addLayout(row2)
        root.addLayout(btn_row)

    def _copy(self):
        QGuiApplication.clipboard().setText(self.translated.toPlainText())

    def _paste(self):
        text = self.translated.toPlainText().strip()
        if text:
            self.pasteRequested.emit(text)
        self.close()

    def _export(self):
        text = self.translated.toPlainText().strip()
        if text:
            self.exportRequested.emit(text)
        self.close()

    def _switch(self):
        self.switchDirection.emit()

    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)
