# -*- coding: utf-8 -*-
"""程序入口：启动服务线程 + 主窗口（或 --headless 纯后台）。

用法:
  python -m backend.main [--port 20128] [--host 127.0.0.1] [--headless]
  ZhuanJia.exe            # 主窗口模式：打开即运行，关窗即退出（可选驻留托盘）
  ZhuanJia.exe --headless # 纯后台服务
"""
import argparse
import logging
import logging.handlers
import os
import socket
import sys
import threading
import time


def setup_logging():
    from . import store as store_mod
    handler = logging.handlers.RotatingFileHandler(
        store_mod.logs_dir() + "\\zhuanjia.log", maxBytes=2 * 1024 * 1024,
        backupCount=3, encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if not getattr(sys, "frozen", False):
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(console)


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host or "127.0.0.1", port)) == 0


def acquire_single_instance(data_dir: str):
    """D1：Windows 命名互斥体单实例锁（按数据目录区分，不同目录可各跑一个实例）。
    返回 (是否拿到锁, 句柄)。非 Windows 或创建失败时返回 (True, None) —— 失败忽略，不阻塞启动；
    已存在同名互斥体（返回码 ERROR_ALREADY_EXISTS=183）说明已有实例在运行 → (False, None)。"""
    if sys.platform != "win32":
        return True, None
    try:
        import ctypes
        import hashlib
        name = "Local\\ZhuanJia_" + hashlib.sha1(os.path.abspath(data_dir).lower().encode("utf-8")).hexdigest()[:12]
        kernel32 = ctypes.windll.kernel32
        kernel32.SetLastError(0)
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            return True, None  # 无法创建互斥体：忽略单实例检查，正常启动
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass
            return False, None
        return True, handle  # 句柄保持到进程退出，由系统回收
    except Exception:
        return True, None


class ServerRunner:
    """在后台线程中管理 uvicorn 服务的启停。"""

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.server = None
        self.thread = None
        self.occupied = False  # 端口被其他实例占用

    def start(self) -> bool:
        if self.running:
            return True
        if port_in_use(self.host, self.port):
            self.occupied = True
            return False
        import uvicorn
        from .server import app, set_runtime_port
        set_runtime_port(self.port)
        config = uvicorn.Config(app, host=self.host, port=self.port,
                                log_config=None, access_log=False, lifespan="on")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True, name="uvicorn")
        self.thread.start()
        for _ in range(100):  # 最多等 10 秒就绪
            if self.server.started:
                return True
            if not self.thread.is_alive():
                return False
            time.sleep(0.1)
        return self.server.started

    def stop(self):
        if self.server:
            self.server.should_exit = True
            if self.thread:
                self.thread.join(timeout=5)
        self.server = None
        self.thread = None

    @property
    def running(self) -> bool:
        return bool(self.server and self.server.started
                    and self.thread and self.thread.is_alive()
                    and not self.server.should_exit)


def main():
    parser = argparse.ArgumentParser(description="API砖家 ZhuanJia")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--headless", action="store_true", help="无窗口纯后台服务")
    args = parser.parse_args()

    setup_logging()
    from . import store as store_mod
    st = store_mod.get_store()
    host = args.host or st.settings["host"]
    try:
        port = args.port or int(st.settings["port"])
    except (TypeError, ValueError):
        port = 20128  # settings 已被 store.sanitize_settings 兜底；此处再防御一次
    log = logging.getLogger("zhuanjia")

    # D1：单实例互斥 —— 第二次双击启动不再弹第二个窗口，而是打开已运行实例的管理面板
    _inst_ok, _inst_handle = acquire_single_instance(store_mod.data_dir())
    if not _inst_ok:
        if args.headless:
            log.error("已有实例在运行（端口 %s:%s），本次启动取消。", host, port)
            sys.exit(2)
        try:
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{port}/admin")
        except Exception:
            pass
        log.info("已有实例在运行，已打开管理面板 http://127.0.0.1:%s/admin", port)
        return

    if args.headless:
        runner = ServerRunner(host, port)
        if not runner.start():
            msg = f"端口 {host}:{port} 已被占用，无法启动服务。"
            log.error(msg)
            sys.exit(2)
        log.info("ZhuanJia headless serving at http://%s:%d", host, port)
        threading.Event().wait()  # 主线程永久阻塞，服务随进程存活
        return

    # 主窗口模式
    from .window import MainWindow
    runner = ServerRunner(host, port)
    win = MainWindow(runner, host, port)
    win.run()


if __name__ == "__main__":
    main()
