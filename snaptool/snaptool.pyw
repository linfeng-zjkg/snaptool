"""免登录微信截图工具：全局 Alt+A 截图 + 标注 + 翻译。"""
from __future__ import annotations

import os
import re
import sys
import traceback
from datetime import datetime

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QPoint, QRect, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
    QWidget,
)

import capture
from capture import grab_virtual, set_dpi_awareness, virtual_rect
from editor import AnnotationEditor
from hotkey import HOTKEY_ID, WM_HOTKEY, HotkeyFilter
from selection import SelectWindow
from translate import TranslateAllWorker, TranslateWorker, WarmupThread, translate_text
from translate_dialog import TranslateResultDialog

APP_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(APP_DIR, "snaptool.log")


def log(message: str) -> None:
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {message}\n")
    except Exception:
        pass


def make_icon() -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setBrush(QColor("#2f80ed"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    font = QFont("Microsoft YaHei", 30)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor("white"))
    p.drawText(pix.rect(), Qt.AlignCenter, "截")
    p.end()
    return QIcon(pix)


class HiddenWindow(QWidget):
    """承载 RegisterHotKey 的隐藏窗口，直接接收 WM_HOTKEY。"""

    hotkeyPressed = Signal()

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setGeometry(-300, -300, 1, 1)
        self.setWindowOpacity(0.0)
        self.show()

    def nativeEvent(self, eventType, message):
        try:
            msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                log("收到 WM_HOTKEY")
                self.hotkeyPressed.emit()
                return True, 0
        except Exception:
            pass
        return super().nativeEvent(eventType, message)


class DimOverlay(QWidget):
    """标注编辑期间压暗屏幕其余部分，截图窗口保持明亮。"""

    def __init__(self):
        super().__init__(
            None,
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setGeometry(virtual_rect())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 160))
        painter.end()


class SnapApp:
    def __init__(self, app: QApplication):
        self.app = app
        self.selector: SelectWindow | None = None
        self.dim: DimOverlay | None = None
        self.editor: AnnotationEditor | None = None
        self.translate_dialog: TranslateResultDialog | None = None
        self.worker: TranslateWorker | None = None
        self.last_crop = None
        self.last_rect = QRect()
        self.last_translation_applied = False  # 译文是否已覆盖到截图（整图翻译）
        self.settings = QSettings("SnapTool", "Settings")
        self.target = self.settings.value("target", "auto", str)

        self.tray = QSystemTrayIcon(make_icon(), app)
        self.tray.setToolTip("截图工具 · Alt+A 截图")
        self._build_menu()
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

        self.hidden = HiddenWindow()
        self.hidden.hotkeyPressed.connect(self.start_capture)
        self.hotkey = HotkeyFilter(int(self.hidden.winId()), self.start_capture)
        ok = self.hotkey.register()
        if not ok:
            self.tray.showMessage(
                "截图工具", "Alt+A 注册失败（可能被微信等程序占用），仍可从托盘菜单截图。",
                QSystemTrayIcon.Warning, 4000,
            )
        self.warmup = WarmupThread()
        self.warmup.start()
        log(f"启动成功，热键注册={ok}，翻译方向={self.target}")

    # ---------------- 托盘 ----------------
    def _build_menu(self):
        menu = QMenu()
        capture_action = menu.addAction("截图（Alt+A）")
        capture_action.triggered.connect(self.start_capture)
        image_action = menu.addAction("翻译图片文字（打开图片）...")
        image_action.triggered.connect(self.translate_image_file)
        menu.addSeparator()

        self.target_action = menu.addAction("")
        self._refresh_target_action()
        self.target_action.triggered.connect(self.toggle_target)

        self.autostart_action = menu.addAction("开机自动启动")
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(self._is_autostart())
        self.autostart_action.triggered.connect(self.toggle_autostart)

        menu.addSeparator()
        help_action = menu.addAction("使用说明")
        help_action.triggered.connect(self.show_help)
        quit_action = menu.addAction("退出")
        quit_action.triggered.connect(self.quit)
        self.tray.setContextMenu(menu)

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            self.start_capture()

    def _refresh_target_action(self):
        labels = {"auto": "自动识别", "zh-CN": "英 → 中", "en": "中 → 英"}
        self.target_action.setText(f"翻译方向：{labels[self.target]}（点击切换）")

    def toggle_target(self):
        order = ["auto", "zh-CN", "en"]
        self.target = order[(order.index(self.target) + 1) % len(order)]
        self.settings.setValue("target", self.target)
        self._refresh_target_action()
        self.tray.showMessage("截图工具", f"翻译方向：{self.target_action.text()}",
                              QSystemTrayIcon.Information, 2000)

    def _autostart_command(self) -> str:
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.exists(pythonw):
            pythonw = sys.executable
        return f'"{pythonw}" "{os.path.abspath(__file__)}"'

    def _is_autostart(self) -> bool:
        settings = QSettings(
            r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run",
            QSettings.NativeFormat,
        )
        return bool(settings.value("SnapTool", ""))

    def toggle_autostart(self, checked: bool):
        settings = QSettings(
            r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run",
            QSettings.NativeFormat,
        )
        if checked:
            settings.setValue("SnapTool", self._autostart_command())
        else:
            settings.remove("SnapTool")
        settings.sync()

    def show_help(self):
        QMessageBox.information(
            None,
            "使用说明",
            "1. 按 Alt+A 或点击托盘图标，屏幕变暗后拖动鼠标框选区域（选区内明亮、选区外变暗）。\n"
            "2. 在下方工具栏选择：矩形、椭圆、箭头、画笔、马赛克、文字、翻译。\n"
            "3. 工具栏可选颜色（含自定义）、画笔粗细和文字字号；先选颜色/字号再添加文字。\n"
            "4. 点击已有文字可选中，选中后改颜色/字号立即生效；按住文字拖动可移动位置；双击文字可改内容并可在输入时拖动编辑框，Delete 删除。\n"
            "5. Ctrl+Z 撤销，Ctrl+Y 重做；Ctrl+C 复制，Ctrl+S 保存。\n"
            "6. 复制：把标注后的图片放入剪贴板并退出；保存：导出 PNG/JPG 后自动退出。\n"
            "7. 翻译：点“翻译”即自动识别整张截图中的所有英文并逐处翻译成中文（覆盖原文），无需框选。\n"
            "8. 托盘“翻译图片文字（打开图片）...”可直接翻译本地图片中的英文。\n"
            "9. 截图/批注后停止操作约 1.5 秒，会自动把结果复制到剪贴板并退出（连续操作会重新计时，不会中断叠加）。\n"
            "10. Esc 取消选区或关闭标注窗口。",
        )

    # ---------------- 截图流程 ----------------
    def start_capture(self):
        if self.dim:
            self.dim.close()
            self.dim = None
        if self.translate_dialog:
            self.translate_dialog.close()
            self.translate_dialog = None
        if self.editor:
            self.editor.close()
            self.editor = None
        if self.selector:
            self.selector.close()
            self.selector = None
        try:
            image = grab_virtual()
        except Exception as exc:
            log("截图失败: " + traceback.format_exc())
            self.tray.showMessage("截图工具", f"截图失败：{exc}", QSystemTrayIcon.Critical, 3000)
            return
        self.selector = SelectWindow(image, virtual_rect())
        self.selector.captured.connect(self.on_captured)
        self.selector.show()
        self.selector.raise_()
        self.selector.activateWindow()

    def on_captured(self, rect: QRect):
        full = self.selector.full_image if self.selector else grab_virtual()
        self._open_editor(full.copy(rect), rect.topLeft())

    def _open_editor(self, qimg: QImage, origin: QPoint):
        if self.editor:
            self.editor.close()
        if self.dim:
            self.dim.close()
        self.dim = DimOverlay()
        self.dim.show()
        self.editor = AnnotationEditor(qimg, origin)
        self.editor.translateRequested.connect(self.do_translate)
        self.editor.translateAllRequested.connect(self.do_translate_all)
        self.editor.restartRequested.connect(self.start_capture)
        self.editor.closedByUser.connect(self._on_editor_closed)
        self.editor.autoFinished.connect(self._on_auto_finished)
        self.editor.show()
        self.editor.raise_()
        self.editor.activateWindow()

    def translate_image_file(self):
        """打开本地图片，直接识别并翻译图中文字。"""
        path, _ = QFileDialog.getOpenFileName(
            None, "选择要翻译的图片", "",
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if not path:
            return
        qimg = QImage(path)
        if qimg.isNull():
            QMessageBox.warning(None, "打开失败", "无法读取图片：" + path)
            return
        desktop = virtual_rect()
        origin = QPoint(
            desktop.left() + max(0, (desktop.width() - qimg.width()) // 2),
            desktop.top() + max(0, (desktop.height() - qimg.height()) // 2),
        )
        self._open_editor(qimg, origin)
        self.do_translate_all()

    def _on_editor_closed(self):
        if self.dim is not None:
            self.dim.close()
            self.dim = None
        if self.editor is not None:
            self.editor = None

    def _on_auto_finished(self):
        self.tray.showMessage(
            "截图工具", "截图已复制到剪贴板，可直接粘贴（Ctrl+V）",
            QSystemTrayIcon.Information, 2500,
        )

    # ---------------- 翻译流程 ----------------
    def do_translate(self, rect: QRect):
        if not self.editor:
            return
        self.last_crop = self.editor.base.copy(rect)
        self.last_rect = QRect(rect)
        self.last_translation_applied = False
        self._run_translate(self.last_crop, self.target)

    def do_translate_all(self):
        """整图翻译：把所有英文翻译成中文，并把译文覆盖到截图对应位置。"""
        if not self.editor:
            return
        full = self.editor.base
        self.last_crop = full.copy()
        self.last_rect = QRect(0, 0, full.width(), full.height())
        self.last_translation_applied = True
        if self.translate_dialog:
            self.translate_dialog.close()
            self.translate_dialog = None
        self.editor.pause_auto_finish()  # 翻译期间不自动退出
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.tray.showMessage("截图翻译", "正在识别并翻译图中的英文…",
                              QSystemTrayIcon.Information, 2000)
        self.all_worker = TranslateAllWorker(full)
        self.all_worker.resultReady.connect(self._on_translate_all_result)
        self.all_worker.error.connect(self._on_translate_all_error)
        self.all_worker.start()

    def _on_translate_all_error(self, msg: str):
        self._finish_busy()
        if self.editor is not None:
            self.editor.resume_auto_finish()
        log(msg)
        self.tray.showMessage("截图翻译", msg[:80], QSystemTrayIcon.Warning, 3000)

    def _on_translate_all_result(self, blocks: list):
        self._finish_busy()
        if self.editor is None:
            return
        if not blocks:
            self.editor.resume_auto_finish()
            self.tray.showMessage("截图翻译", "图中没有识别到需要翻译的英文。",
                                  QSystemTrayIcon.Information, 2500)
            return
        # 逐处把英文替换为译文，直接显示在截图上，不弹结果窗口
        self.editor.translate_all(blocks)
        self.editor.resume_auto_finish()
        self.editor.raise_()
        self.tray.showMessage("截图翻译", "已将图中的英文翻译成中文。",
                              QSystemTrayIcon.Information, 2000)

    def _run_translate(self, qimg, target: str):
        if self.translate_dialog:
            self.translate_dialog.close()
            self.translate_dialog = None
        if self.editor is not None:
            self.editor.pause_auto_finish()  # 翻译期间不自动退出
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.tray.showMessage("截图翻译", "正在识别文字…", QSystemTrayIcon.Information, 2000)
        self.worker = TranslateWorker(qimg, target)
        self.worker.resultReady.connect(self._show_result)
        self.worker.error.connect(self._on_translate_error)
        self.worker.start()

    def _finish_busy(self):
        QApplication.restoreOverrideCursor()

    def _on_translate_error(self, msg: str):
        self._finish_busy()
        if self.editor is not None:
            self.editor.resume_auto_finish()
        log(msg)
        self.tray.showMessage("截图翻译", msg[:80], QSystemTrayIcon.Warning, 3000)

    def _show_result(self, original: str, translated: str, target: str):
        target = target or self.target
        self._finish_busy()
        if not original.strip():
            text, ok = QInputDialog.getText(
                None, "手动输入", "未识别到文字，请输入要翻译的内容："
            )
            if ok and text.strip():
                if target == "auto":
                    target = "en" if re.search(r"[\u4e00-\u9fff]", text) else "zh-CN"
                try:
                    translated = translate_text(" ".join(text.splitlines()), target)
                except Exception as exc:
                    translated = ""
                    self.tray.showMessage("截图翻译", f"翻译失败：{exc}", QSystemTrayIcon.Warning, 3000)
                original = text
            else:
                if self.editor is not None:
                    self.editor.resume_auto_finish()
                return
        note = "" if translated.strip() else "译文获取失败，可直接编辑上方文本框。"
        dlg = TranslateResultDialog(original, translated, target, note)
        dlg.closed.connect(self._on_translate_dialog_closed)
        dlg.pasteRequested.connect(self._paste_translation)
        dlg.exportRequested.connect(self._export_translation)
        dlg.switchDirection.connect(
            lambda: self._run_translate(self.last_crop, "en" if target == "zh-CN" else "zh-CN")
        )
        self.translate_dialog = dlg
        if self.editor:
            dlg.move(min(self.editor.x() + 30, virtual_rect().right() - 470),
                     max(virtual_rect().top(), self.editor.y() - 60))
        dlg.show()
        dlg.raise_()

    def _on_translate_dialog_closed(self):
        if self.editor is not None:
            self.editor.resume_auto_finish()

    def _paste_translation(self, text: str):
        if not self.editor:
            return
        self.editor.add_translation_block(self.last_rect, text)
        self.editor.raise_()

    def _export_translation(self, text: str):
        if not self.editor:
            return
        if not self.last_translation_applied:
            self.editor.add_translation_block(self.last_rect, text)
        # save() 成功后会自动关闭编辑器
        self.editor.save()

    # ---------------- 退出 ----------------
    def quit(self):
        self.hotkey.unregister()
        self.tray.hide()
        self.app.quit()


def main():
    set_dpi_awareness()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("SnapTool")
    try:
        snap = SnapApp(app)
        app.aboutToQuit.connect(lambda: snap.hotkey.unregister())
        sys.exit(app.exec())
    except Exception:
        log("启动异常:\n" + traceback.format_exc())
        QMessageBox.critical(None, "截图工具启动失败", traceback.format_exc()[:1500])
        sys.exit(1)


if __name__ == "__main__":
    main()
