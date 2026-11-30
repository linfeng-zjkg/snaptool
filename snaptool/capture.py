"""屏幕捕获：整屏（含多显示器）抓取与坐标换算。"""
from __future__ import annotations

import ctypes

from PIL import ImageGrab
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


def set_dpi_awareness() -> None:
    """让窗口坐标与物理像素一致，避免 125%/150% 缩放下选区错位。"""
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def virtual_rect() -> QRect:
    """返回虚拟桌面在所有屏幕上的总矩形（可能是负坐标）。"""
    user32 = ctypes.windll.user32
    return QRect(
        user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


def grab_virtual() -> QImage:
    """抓取整个虚拟桌面，返回与 virtual_rect() 对应的 QImage。"""
    r = virtual_rect()
    pil = ImageGrab.grab(
        bbox=(r.x(), r.y(), r.x() + r.width(), r.y() + r.height()),
        all_screens=True,
    )
    return pil_to_qimage(pil)


def pil_to_qimage(pil) -> QImage:
    pil = pil.convert("RGBA")
    data = pil.tobytes("raw", "RGBA")
    return QImage(data, pil.width, pil.height, QImage.Format.Format_RGBA8888).copy()


def qimage_to_pil(qimg: QImage):
    from io import BytesIO
    from PySide6.QtCore import QBuffer, QIODevice
    from PIL import Image

    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    qimg.save(buf, "PNG")
    buf.close()
    return Image.open(BytesIO(bytes(buf.data()))).convert("RGB")
