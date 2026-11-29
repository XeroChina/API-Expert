# -*- coding: utf-8 -*-
"""API砖家 主窗口：打开即自动运行服务，关闭窗口默认完全退出（可勾选驻留托盘）。

布局说明（修复记录）：所有控件在 _build 内一次性创建完毕；
轮询循环均带异常保护，任何一处 UI 异常不会中断状态刷新。
"""
import os
import threading
import webbrowser
import tkinter as tk

from . import APP_NAME, __version__
from . import store as store_mod
from .tray import TrayApp, get_autostart, set_autostart

BG = "#0f1222"
BG2 = "#161a2e"
PANEL = "#1a1f36"
BORDER = "#2c3357"
TEXT = "#e6e9f5"
MUTED = "#8b93b5"
ACCENT = "#3e6fe0"
ACCENT2 = "#5b8cff"
OK = "#34d399"
ERR = "#f87171"
WARN = "#fbbf24"


class MainWindow:
    def __init__(self, runner, host: str, port: int):
        self.runner = runner
        self.host = host
        self.port = port
        self.st = store_mod.get_store()
        self.tray = None
        self._quitting = False

        self.root = tk.Tk()
        self.root.title(APP_NAME)
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        # 高分屏适配：按 tk 缩放因子放大窗口，避免内容溢出被裁掉
        try:
            scale = float(self.root.tk.call("tk", "scaling")) / 1.3333  # 相对 96dpi
            scale = max(1.0, min(scale, 2.5))
        except Exception:
            scale = 1.0
        w, h = int(460 * scale), int(430 * scale)
        self.root.geometry(f"{w}x{h}")
        try:
            from . import store as sm
            ico = os.path.normpath(os.path.join(sm.resource_dir(), "..", "assets", "zhuanjia.ico"))
            if os.path.exists(ico):
                self.root.iconbitmap(ico)
        except Exception:
            pass
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        # 打开即自动启动服务
        self.root.after(200, self._auto_start)

    # ---------- UI ----------
    def _build(self):
        r = self.root
        pad = dict(bg=BG)

        tk.Label(r, text="🧱 API砖家", font=("Segoe UI", 21, "bold"), fg=TEXT, **pad).pack(pady=(24, 2))
        tk.Label(r, text="本地 API 聚合智能路由器 · 服务随窗口运行",
                 font=("Segoe UI", 10), fg=MUTED, bg=BG).pack(pady=(0, 16))

        # 状态条
        status_bar = tk.Frame(r, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        status_bar.pack(fill="x", padx=28, ipady=10)
        self.canvas_dot = tk.Canvas(status_bar, width=14, height=14, bg=PANEL, highlightthickness=0)
        self.canvas_dot.pack(side="left", padx=(16, 8), pady=8)
        self.lbl_status = tk.Label(status_bar, text="正在启动服务…", font=("Segoe UI", 11, "bold"),
                                   fg=MUTED, bg=PANEL)
        self.lbl_status.pack(side="left")
        self.lbl_url = tk.Label(status_bar, text="", font=("Consolas", 10), fg=MUTED, bg=PANEL)
        self.lbl_url.pack(side="right", padx=14)

        # 微缩仪表：今日用量 + 渠道健康
        dash = tk.Frame(r, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        dash.pack(fill="x", padx=28, pady=(10, 0), ipady=8)
        self.lbl_dash = tk.Label(dash, text="今日请求 - · 成功率 - · 渠道 -/-",
                                 font=("Segoe UI", 10), fg=MUTED, bg=PANEL)
        self.lbl_dash.pack(anchor="w", padx=16)

        # 按钮区
        btns = tk.Frame(r, bg=BG)
        btns.pack(fill="x", padx=28, pady=18)
        self.btn_panel = tk.Button(btns, text="打开管理面板", font=("Segoe UI", 11, "bold"),
                                   bg=ACCENT, fg="#fff", activebackground=ACCENT2,
                                   relief="flat", cursor="hand2", pady=9,
                                   command=self.open_dashboard)
        self.btn_panel.pack(fill="x")
        row = tk.Frame(btns, bg=BG)
        row.pack(fill="x", pady=(10, 0))
        self.btn_toggle = tk.Button(row, text="停止服务", font=("Segoe UI", 10),
                                    bg=PANEL, fg=TEXT, activebackground=BG2,
                                    relief="flat", cursor="hand2", pady=7,
                                    command=self.toggle_server)
        self.btn_toggle.pack(side="left", fill="x", expand=True, ipadx=8)
        self.btn_exit = tk.Button(row, text="退出程序", font=("Segoe UI", 10),
                                  bg=PANEL, fg=ERR, activebackground=BG2,
                                  relief="flat", cursor="hand2", pady=7,
                                  command=self.quit_all)
        self.btn_exit.pack(side="left", fill="x", expand=True, padx=(10, 0), ipadx=8)

        # 勾选项
        opts = tk.Frame(r, bg=BG)
        opts.pack(fill="x", padx=28, pady=(4, 0))
        self.var_tray = tk.BooleanVar(value=bool(self.st.settings.get("tray_on_close", False)))
        self.var_autostart = tk.BooleanVar(value=get_autostart())
        tk.Checkbutton(opts, text="关闭窗口时最小化到托盘（服务继续运行）", variable=self.var_tray,
                       command=self.save_opts, bg=BG, fg=TEXT, selectcolor=BG2,
                       activebackground=BG, activeforeground=TEXT,
                       font=("Segoe UI", 9), cursor="hand2").pack(anchor="w", pady=2)
        tk.Checkbutton(opts, text="开机自动启动", variable=self.var_autostart,
                       command=self.save_opts, bg=BG, fg=TEXT, selectcolor=BG2,
                       activebackground=BG, activeforeground=TEXT,
                       font=("Segoe UI", 9), cursor="hand2").pack(anchor="w", pady=2)

        tk.Label(r, text=f"v{__version__} · 数据目录: {store_mod.data_dir()}",
                 font=("Segoe UI", 8), fg=MUTED, bg=BG, wraplength=400, justify="left").pack(side="bottom", pady=(0, 10))

        self.root.after(1500, self._refresh_dash)  # 之后由 _refresh_dash 每 30 秒自续

    # ---------- 微缩仪表 ----------
    def _refresh_dash(self):
        if self._quitting:
            return
        try:
            t = self.st.today_stats()
            chans = self.st.config["channels"]
            enabled = sum(1 for c in chans if c.get("enabled", True))
            rate = f"{(t['success'] / t['total'] * 100):.0f}%" if t["total"] else "-"
            self.lbl_dash.config(text=f"今日请求 {t['total']} · 成功率 {rate} · 渠道 {enabled}/{len(chans)}")
        except Exception:
            pass
        self.root.after(30000, self._refresh_dash)

    # ---------- 行为 ----------
    def _auto_start(self):
        threading.Thread(target=self._start_bg, daemon=True).start()
        self._poll_status()

    def _start_bg(self):
        try:
            self.runner.start()
            if self.runner.running:
                self._notify_tray("API砖家已启动", f"管理面板: http://127.0.0.1:{self.port}/admin")
        except Exception as e:
            self._bg_error = f"{type(e).__name__}: {e}"

    def _poll_status(self):
        """状态轮询：整体 try/except 保护，确保循环永不中断。"""
        if self._quitting:
            return
        try:
            if self.runner.occupied:
                color, txt = WARN, "端口被占用（可能已有实例在运行）"
                url = f"http://127.0.0.1:{self.port}"
                self.btn_toggle.config(text="重试启动", state="normal")
            elif self.runner.running:
                color, txt = OK, "服务运行中"
                url = f"http://{self.host}:{self.port}/v1"
                self.btn_toggle.config(text="停止服务", state="normal")
            elif getattr(self, "_bg_error", None):
                color, txt = ERR, f"服务启动失败：{self._bg_error[:60]}"
                url = ""
                self.btn_toggle.config(text="重试启动", state="normal")
            else:
                color, txt = ERR if self._started_once else MUTED, "服务已停止"
                url = ""
                self.btn_toggle.config(text="启动服务", state="normal")
            self.lbl_status.config(text=txt, fg=color)
            self.lbl_url.config(text=url)
            self._draw_dot(color)
        except Exception:
            pass  # 任何 UI 异常不中断轮询
        if not self._quitting:
            self.root.after(800, self._poll_status)

    _started_once = False

    def _draw_dot(self, color):
        c = self.canvas_dot
        c.delete("all")
        c.create_oval(2, 2, 12, 12, fill=color, outline="")

    def toggle_server(self):
        self._bg_error = None
        if self.runner.running:
            self.runner.stop()
        else:
            self.runner.occupied = False
            self._started_once = True
            threading.Thread(target=self.runner.start, daemon=True).start()

    def open_dashboard(self):
        webbrowser.open(f"http://127.0.0.1:{self.port}/admin")

    def save_opts(self):
        self.st.update_settings({"tray_on_close": bool(self.var_tray.get())})
        set_autostart(bool(self.var_autostart.get()))

    def on_close(self):
        if self.var_tray.get():
            self.withdraw_to_tray()
        else:
            self.quit_all()

    def withdraw_to_tray(self):
        if self.tray is None:
            self.tray = TrayApp(self.port, on_show=self._restore, on_quit=self.quit_all)
            self.tray.start()
        self.root.withdraw()

    def _restore(self):
        self.root.after(0, lambda: (self.root.deiconify(), self.root.lift(), self.root.focus_force()))

    def quit_all(self):
        self._quitting = True
        try:
            self.runner.stop()
        except Exception:
            pass
        try:
            if self.tray:
                self.tray.icon.stop()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def _notify_tray(self, title: str, msg: str):
        try:
            if self.tray and self.tray.icon and self.tray.icon.HAS_NOTIFICATION:
                self.tray.icon.notify(msg, title)
        except Exception:
            pass

    def run(self):
        self.root.mainloop()
