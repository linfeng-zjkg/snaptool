"""截图翻译：离线 OCR + 在线翻译（带手动输入兜底）。"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QColor, QImage

from capture import qimage_to_pil

_ocr_engine = None


def ocr_qimage(qimg: QImage) -> str:
    import numpy as np

    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr import RapidOCR

        _ocr_engine = RapidOCR()
    pil = qimage_to_pil(qimg)
    result = _ocr_engine(np.array(pil))
    txts = getattr(result, "txts", None)
    if not txts:
        return ""
    lines = [t.strip() for t in txts if t and t.strip()]
    return "\n".join(lines)


def ocr_qimage_boxes(qimg: QImage) -> list[tuple[tuple[int, int, int, int], str]]:
    """识别图中所有文字，返回每处文字的外接矩形（图片坐标）和文本。"""
    import numpy as np

    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr import RapidOCR

        _ocr_engine = RapidOCR()
    pil = qimage_to_pil(qimg)
    result = _ocr_engine(np.array(pil))
    txts = getattr(result, "txts", None) or ()
    boxes = getattr(result, "boxes", None)
    items: list[tuple[tuple[int, int, int, int], str]] = []
    for i, txt in enumerate(txts):
        text = str(txt).strip()
        if not text:
            continue
        if boxes is None or i >= len(boxes):
            continue
        pts = boxes[i]
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        rect = (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))
        items.append((rect, text))
    return items


def translate_text(text: str, target: str = "zh-CN") -> str:
    """先尝试 Google，失败后走 MyMemory；均失败则抛异常。"""
    if not text.strip():
        return ""
    errors = []

    try:
        url = "https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(
            {
                "client": "gtx",
                "sl": "auto",
                "tl": target,
                "dt": "t",
                "q": text,
            }
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        return "".join(seg[0] for seg in data[0] if seg and seg[0])
    except Exception as exc:
        errors.append(f"Google: {exc}")

    source = "zh-CN" if re.search(r"[\u4e00-\u9fff]", text) else "en"
    try:
        url = "https://api.mymemory.translated.net/get?" + urllib.parse.urlencode(
            {"q": text, "langpair": f"{source}|{target}"}
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        translated = data["responseData"]["translatedText"]
        if translated:
            return translated
    except Exception as exc:
        errors.append(f"MyMemory: {exc}")
    raise RuntimeError("；".join(errors))


class TranslateWorker(QThread):
    resultReady = Signal(str, str, str)  # 原文、译文、实际目标语言
    error = Signal(str)

    def __init__(self, qimg: QImage, target: str):
        super().__init__()
        self.qimg = qimg.copy()
        self.target = target

    def run(self):
        try:
            text = ocr_qimage(self.qimg)
        except Exception as exc:
            self.error.emit(f"文字识别失败：{exc}")
            return
        if not text.strip():
            self.resultReady.emit("", "", self.target)
            return
        target = self.target
        if target == "auto":
            target = "en" if re.search(r"[\u4e00-\u9fff]", text) else "zh-CN"
        try:
            translated = translate_text(" ".join(text.splitlines()), target)
            if "SELECT TWO DISTINCT LANGUAGES" in translated.upper():
                raise RuntimeError(translated)
        except Exception as exc:
            translated = ""
            self.error.emit(f"翻译服务不可用：{exc}")
        self.resultReady.emit(text, translated, target)


class TranslateAllWorker(QThread):
    """整图翻译：识别所有英文文本块并逐块译成中文，返回原文位置与译文。"""
    # [(rect(x1,y1,x2,y2), original, translated), ...]
    resultReady = Signal(list)
    error = Signal(str)

    def __init__(self, qimg: QImage):
        super().__init__()
        self.qimg = qimg.copy()

    def run(self):
        try:
            items = ocr_qimage_boxes(self.qimg)
        except Exception as exc:
            self.error.emit(f"文字识别失败：{exc}")
            return
        results = []
        for rect, text in items:
            # 只处理包含英文字母的文本块，中文原样保留
            if not re.search(r"[A-Za-z]", text):
                continue
            one_line = " ".join(text.splitlines())
            try:
                translated = translate_text(one_line, "zh-CN")
                if "SELECT TWO DISTINCT LANGUAGES" in translated.upper():
                    continue
            except Exception:
                continue
            if translated.strip():
                results.append((rect, text, translated.strip()))
        self.resultReady.emit(results)


class WarmupThread(QThread):
    """后台预加载 OCR 模型，避免首次翻译等待过久。"""

    def run(self):
        try:
            blank = QImage(8, 8, QImage.Format.Format_RGB32)
            blank.fill(QColor("white"))
            ocr_qimage(blank)
        except Exception:
            pass
