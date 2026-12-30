# -*- coding: utf-8 -*-
"""系统托盘：pystray + Pillow 生成图标；开机自启通过 HKCU Run 键。"""
import ctypes
import os
import sys
import threading
import webbrowser

from . import APP_NAME
from . import store as store_mod

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "ZhuanJia"


def current_exe_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" "{store_mod.app_dir()}"'


def get_autostart() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
            winreg.QueryValueEx(key, RUN_VALUE_NAME)
            return True
    except OSError:
        return False


def set_autostart(enable: bool):
    try:
        import winreg
        if enable:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, current_exe_command())
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, RUN_VALUE_NAME)
            except FileNotFoundError:
                pass
        return True
    except OSError:
        return False


def _icon_image():
    from PIL import Image, ImageDraw
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 砖块意象：深蓝底 + 砖色方块 + 路由连线
    d.rounded_rectangle([2, 2, size - 2, size - 2], radius=14, fill=(43, 30, 24, 255))
    d.rounded_rectangle([8, 22, 30, 42], radius=4, fill=(196, 90, 62, 255))
    d.rounded_rectangle([34, 22, 56, 42], radius=4, fill=(212, 116, 84, 255))
    d.line([(30, 32), (34, 32)], fill=(240, 200, 170, 255), width=3)
    d.line([(16, 22), (16, 14), (48, 14), (48, 22)], fill=(96, 165, 250, 255), width=3)
    return img


class TrayApp:
    """驻留托盘时的图标。菜单：显示主窗口 / 最小化到托盘 / 打开管理面板 / 退出。

    线程模型（v1.2.1 修复）：
    - start() 只做一次轻量的 pystray 可导入检查并拉起托盘线程，立刻返回、绝不阻塞调用方；
      旧版在调用线程里 `_ready.wait(timeout=3)` 等待一个从未被 set 的事件，导致点「关闭到托盘」
      时 Tk 主线程必卡 3 秒。
    - 图标创建与消息循环都在托盘线程内；图标真正显示后由 pystray 的 setup 回调置位 _ready。
    - notify() 在图标就绪前先暂存，就绪后补发（避免 NIM_MODIFY 打到还没 NIM_ADD 的图标上静默丢失）。
    - on_show / on_hide / on_quit / on_fail 回调都发生在托盘线程，调用方需自行切回 UI 线程。
    """

    def __init__(self, port: int, on_show=None, on_quit=None, on_hide=None, on_fail=None):
        self.port = port
        self.on_show = on_show
        self.on_quit = on_quit
        self.on_hide = on_hide
        self.on_fail = on_fail
        self.icon = None
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._pending = []  # [(title, message)] 图标就绪前暂存的通知

    def start(self) -> bool:
        """拉起托盘线程并立即返回；pystray 不可用时返回 False（由调用方回退为显示主窗口）。"""
        try:
            import pystray  # noqa: F401 - 仅探测可导入性，真正的图标创建在托盘线程里
        except Exception:
            return False
        threading.Thread(target=self._run, name="zhuanjia-tray", daemon=True).start()
        return True

    def _run(self):
        try:
            import pystray
            self.icon = pystray.Icon(
                "ZhuanJia",
                icon=_icon_image(),
                title=f"{APP_NAME} · 端口 {self.port}",
                menu=pystray.Menu(
                    pystray.MenuItem("显示主窗口", self._show, default=True),
                    pystray.MenuItem("最小化到托盘", self._hide),
                    pystray.MenuItem("打开管理面板", self._open_dashboard),
                    pystray.MenuItem("退出（停止服务）", self._quit),
                ),
            )
            # run(setup=...) 在消息循环启动后回调（自定义 setup 需自己把 visible 置 True）
            self.icon.run(setup=self._on_ready)
        except Exception:
            if self.on_fail:
                try:
                    self.on_fail()
                except Exception:
                    pass

    def _on_ready(self, icon):
        """pystray setup 回调（setup 线程）：显示图标、置位就绪并补发暂存通知。"""
        try:
            icon.visible = True
        except Exception:
            pass
        self._ready.set()
        with self._lock:
            pending, self._pending = self._pending, []
        for title, message in pending:
            self._notify_now(title, message)

    def _show(self, *a):
        if self.on_show:
            self.on_show()

    def _hide(self, *a):
        if self.on_hide:
            self.on_hide()

    def _open_dashboard(self, *a):
        webbrowser.open(f"http://127.0.0.1:{self.port}/admin")

    def _quit(self, *a):
        if self.on_quit:
            self.on_quit()
        else:
            os._exit(0)

    def notify(self, title: str, message: str):
        if self._ready.is_set():
            self._notify_now(title, message)
            return
        with self._lock:
            if not self._ready.is_set():
                self._pending.append((title, message))
                return
        self._notify_now(title, message)

    def _notify_now(self, title: str, message: str):
        try:
            if self.icon and self.icon.HAS_NOTIFICATION:
                self.icon.notify(message, title)
        except Exception:
            pass


def fatal_dialog(message: str):
    """无控制台模式下的启动失败弹窗。"""
    try:
        ctypes.windll.user32.MessageBoxW(0, message, f"{APP_NAME} 启动失败", 0x10)
    except Exception:
        pass
