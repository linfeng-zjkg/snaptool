"""离线自检：截图、标注渲染、OCR。运行：python selftest.py"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication

app = QApplication([])

import capture
from editor import AnnotationEditor

print("虚拟桌面:", capture.virtual_rect())
full = capture.grab_virtual()
print("截图尺寸:", full.size())
full.save(os.path.join(os.path.dirname(__file__), "selftest_screen.png"))

rect = QRect(0, 0, min(400, full.width()), min(220, full.height()))
crop = full.copy(rect)
editor = AnnotationEditor(crop, QPoint(0, 0))
editor.shapes = [
    {"type": "rect", "rect": QRect(10, 10, 120, 80), "color": "#ff3b30", "width": 3},
    {"type": "ellipse", "rect": QRect(140, 10, 100, 80), "color": "#007aff", "width": 3},
    {"type": "arrow", "start": QPoint(20, 180), "end": QPoint(160, 130), "color": "#34c759", "width": 4},
    {"type": "pen", "points": [QPoint(200, 180), QPoint(250, 140), QPoint(300, 190)], "color": "#ffcc00", "width": 4},
    {"type": "mosaic", "rect": QRect(300, 20, 80, 60), "block": 12},
    {"type": "text", "pos": QPoint(20, 110), "text": "标注测试 Annotation", "color": "#ff3b30", "width": 3},
]
out = editor.render_all()
out.save(os.path.join(os.path.dirname(__file__), "selftest_annotation.png"))
print("标注渲染完成:", out.size())

# OCR 自检
try:
    from translate import ocr_qimage

    sample = QImage(500, 120, QImage.Format.Format_RGB32)
    sample.fill(QColor("white"))
    p = QPainter(sample)
    font = QFont("Arial", 28)
    p.setFont(font)
    p.setPen(QColor("black"))
    p.drawText(10, 70, "Hello World 123")
    p.end()
    print("OCR 结果:", repr(ocr_qimage(sample)))
except Exception as exc:
    print("OCR 自检失败:", repr(exc))

print("自检结束")
