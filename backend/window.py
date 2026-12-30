# -*- coding: utf-8 -*-
"""API砖家 主窗口：打开即自动运行服务，关闭窗口默认完全退出（可勾选驻留托盘）。

布局说明（修复记录）：所有控件在 _build 内一次性创建完毕；
轮询循环均带异常保护，任何一处 UI 异常不会中断状态刷新。

v1.2 修复：
- 去掉 resizable(False, False)：固定尺寸 + Windows 高分屏缩放下，最小化→还原会被系统
  回退成只剩标题栏的最小尺寸；现改为可缩放 + minsize + 几何记忆（<Configure> 防抖保存、
  <Map>/托盘还原时按保存值重设）。
- UI 重做：状态卡 + 三格指标卡 + 主/次按钮（hover）+ 复制网关地址 + 打开数据目录。
"""
import os
import queue
import re
import sys
import threading
import webbrowser
import tkinter as tk

from . import APP_NAME, __version__
from . import store as store_mod
from .tray import TrayApp, get_autostart, set_autostart

BG = "#0f1222"
BG2 = "#161a2e"
PANEL = "#1a1f36"
PANEL_HOVER = "#232a4a"
BORDER = "#2c3357"
TEXT = "#e6e9f5"
MUTED = "#8b93b5"
ACCENT = "#3e6fe0"
ACCENT2 = "#5b8cff"
OK = "#34d399"
ERR = "#f87171"
WARN = "#fbbf24"

FONT = "Microsoft YaHei UI"

# 逻辑像素（96dpi 基准），实际按屏幕缩放换算
DEFAULT_W, DEFAULT_H = 520, 560
MIN_W, MIN_H = 460, 500

_GEOM_RE = re.compile(r"^(\d{3,5})x(\d{3,5})([+-]\d{1,5})([+-]\d{1,5})$")


# ---------- 纯函数：几何解析（可单测） ----------

def parse_geometry(s):
    """解析 'WxH+X+Y'，合法返回 (w, h, x, y)，非法/空返回 None。"""
    if not isinstance(s, str):
        return None
    m = _GEOM_RE.match(s.strip())
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return None
    x = int(m.group(3))
    y = int(m.group(4))
    # 正则要求 [+-] 前缀；"+100" 形式 int 可解析，"+-" 不匹配；"-100" 需补回负号
    if m.group(3).startswith("-"):
        x = -abs(x)
    if m.group(4).startswith("-"):
        y = -abs(y)
    return w, h, x, y


def format_geometry(w, h, x, y) -> str:
    return f"{int(w)}x{int(h)}+{int(x)}+{int(y)}"


def clamp_geometry(w, h, x, y, screen_w, screen_h, min_w=MIN_W, min_h=MIN_H,
                   default_w=DEFAULT_W, default_h=DEFAULT_H):
    """把几何夹到合理范围：尺寸不小于最小尺寸、窗口标题栏始终留在屏幕内。"""
    try:
        w = int(w)
        h = int(h)
    except (TypeError, ValueError):
        w, h = default_w, default_h
    w = max(w, min_w)
    h = max(h, min_h)
    # 尺寸不超过屏幕太多（防止误存超大值）
    w = min(w, max(min_w, screen_w))
    h = min(h, max(min_h, screen_h))
    try:
        x = int(x)
        y = int(y)
    except (TypeError, ValueError):
        x = (screen_w - w) // 2
        y = (screen_h - h) // 2
    # 保证标题栏可见：至少露出 80px 宽、30px 高
    x = max(-(w - 80), min(x, screen_w - 80))
    y = max(0, min(y, screen_h - 30))
    return w, h, x, y


def centered_geometry(w, h, screen_w, screen_h):
    """首次运行：水平居中、垂直略偏上（给任务栏留空间）。"""
    x = max(0, (screen_w - w) // 2)
    y = max(0, (screen_h - h) // 2 - 40)
    return w, h, x, y


def _enable_dpi_awareness():
    """Windows 高分屏：让窗口按物理像素渲染而不是被系统位图拉伸（发虚）。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class MainWindow:
    def __init__(self, runner, host: str, port: int):
        self.runner = runner
        self.host = host
        self.port = port
        self.st = store_mod.get_store()
        self.tray = None
        self._quitting = False
        self._started_once = False
        self._bg_error = None
        self._geom_after = None
        self._last_normal_geom = None
        self._flash_after = None
        # 托盘线程 → Tk 主线程的事件队列（pystray 回调不在主线程，不能直接操作 Tk）
        self._ui_events: queue.Queue = queue.Queue()

        _enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.title(APP_NAME)
        self.root.configure(bg=BG)
        self.root.resizable(True, True)

        # 高分屏适配：按实际 DPI 换算逻辑尺寸
        try:
            scale = float(self.root.winfo_fpixels("1i")) / 96.0
            scale = max(1.0, min(scale, 2.5))
        except Exception:
            scale = 1.0
        self._scale = scale
        self._min_w, self._min_h = int(MIN_W * scale), int(MIN_H * scale)
        self.root.minsize(self._min_w, self._min_h)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = int(DEFAULT_W * scale), int(DEFAULT_H * scale)

        saved = parse_geometry(self.st.settings.get("window_geometry", ""))
        if saved:
            w, h, x, y = clamp_geometry(*saved, sw, sh,
                                        min_w=self._min_w, min_h=self._min_h,
                                        default_w=w, default_h=h)
        else:
            w, h, x, y = centered_geometry(w, h, sw, sh)
        self._last_normal_geom = (w, h, x, y)
        self.root.geometry(format_geometry(w, h, x, y))

        try:
            from . import store as sm
            ico = os.path.normpath(os.path.join(sm.resource_dir(), "..", "assets", "zhuanjia.ico"))
            if os.path.exists(ico):
                self.root.iconbitmap(ico)
        except Exception:
            pass
        self._build()

        # 窗口几何：<Configure> 防抖保存（只处理 root 自身，取消旧句柄避免事件风暴）
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        # <Map> 兜底：从最小化/隐藏还原后若尺寸塌缩，恢复保存的几何
        self.root.bind("<Map>", self._on_root_map, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        # 托盘回调事件泵：每 50ms 在主线程处理一次托盘线程投递过来的显示/隐藏/退出请求
        self.root.after(50, self._pump_ui_events)
        # 打开即自动启动服务
        self.root.after(200, self._auto_start)
        # 启动时不显示主窗口，只显示托盘图标（服务照常自动启动）
        if self.st.settings.get("start_minimized", False):
            self.withdraw_to_tray()

    # ---------- 几何记忆 ----------
    def _on_root_configure(self, event):
        if event.widget is not self.root:
            return
        try:
            if self.root.state() != "normal":
                return
            w, h = self.root.winfo_width(), self.root.winfo_height()
            if w < self._min_w or h < self._min_h:
                return  # 最小化过程/未完成布局的中间态，不记
            self._last_normal_geom = (w, h, self.root.winfo_x(), self.root.winfo_y())
        except Exception:
            return
        try:
            if self._geom_after:
                self.root.after_cancel(self._geom_after)
        except Exception:
            pass
        self._geom_after = self.root.after(300, self._save_geometry)

    def _save_geometry(self):
        self._geom_after = None
        g = self._last_normal_geom
        if not g or self._quitting:
            return
        try:
            self.st.update_settings({"window_geometry": format_geometry(*g)})
        except Exception:
            pass

    def _on_root_map(self, event):
        if event.widget is not self.root:
            return
        try:
            if self.root.state() != "normal":
                return
            w, h = self.root.winfo_width(), self.root.winfo_height()
            if w < self._min_w or h < self._min_h:
                self.root.after(15, self._reapply_geometry)
        except Exception:
            pass

    def _reapply_geometry(self, immediate=False):
        g = self._last_normal_geom
        if not g:
            return
        try:
            w, h, x, y = clamp_geometry(*g, self.root.winfo_screenwidth(), self.root.winfo_screenheight(),
                                        min_w=self._min_w, min_h=self._min_h)
            self.root.geometry(format_geometry(w, h, x, y))
            if immediate:
                self.root.update_idletasks()
        except Exception:
            pass

    # ---------- UI ----------
    def _card(self, parent, **kw):
        return tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1, **kw)

    def _build(self):
        r = self.root
        r.grid_columnconfigure(0, weight=1)
        r.grid_rowconfigure(0, weight=1)
        body = tk.Frame(r, bg=BG)
        body.grid(row=0, column=0, sticky="nsew")
        body.grid_columnconfigure(0, weight=1)

        # 顶部标题
        head = tk.Frame(body, bg=BG)
        head.grid(row=0, column=0, sticky="ew", padx=26, pady=(22, 12))
        head.grid_columnconfigure(0, weight=1)
        title_line = tk.Frame(head, bg=BG)
        title_line.grid(row=0, column=0, sticky="w")
        tk.Label(title_line, text="🧱 API砖家", font=(FONT, 20, "bold"), fg=TEXT, bg=BG).pack(side="left")
        tk.Label(title_line, text=f" v{__version__} ", font=(FONT, 9, "bold"), fg=ACCENT2, bg=BG2,
                 padx=6, pady=2).pack(side="left", padx=(8, 0), pady=(8, 0))
        tk.Label(head, text="本地 API 聚合智能路由器 · 服务随窗口运行",
                 font=(FONT, 10), fg=MUTED, bg=BG).grid(row=1, column=0, sticky="w", pady=(4, 0))

        # 状态卡
        status_card = self._card(body)
        status_card.grid(row=1, column=0, sticky="ew", padx=26)
        status_card.grid_columnconfigure(1, weight=1)
        self.canvas_dot = tk.Canvas(status_card, width=16, height=16, bg=PANEL, highlightthickness=0)
        self.canvas_dot.grid(row=0, column=0, padx=(14, 8), pady=(12, 2), sticky="w")
        self.lbl_status = tk.Label(status_card, text="正在启动服务…", font=(FONT, 11, "bold"),
                                   fg=MUTED, bg=PANEL, anchor="w")
        self.lbl_status.grid(row=0, column=1, sticky="w", pady=(12, 2))
        self.btn_running = tk.Button(status_card, text="打开已运行实例", font=(FONT, 9),
                                     bg=ACCENT, fg="#fff", activebackground=ACCENT2, activeforeground="#fff",
                                     relief="flat", cursor="hand2", padx=8, pady=3,
                                     command=self.open_dashboard)

        url_row = tk.Frame(status_card, bg=PANEL)
        url_row.grid(row=1, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 10))
        url_row.grid_columnconfigure(0, weight=1)
        self.lbl_url = tk.Label(url_row, text="", font=("Consolas", 10), fg=MUTED, bg=PANEL, anchor="w")
        self.lbl_url.grid(row=0, column=0, sticky="w")
        self.btn_copy = tk.Button(url_row, text="复制地址", font=(FONT, 9), bg=PANEL_HOVER, fg=TEXT,
                                  activebackground=BORDER, activeforeground=TEXT, relief="flat",
                                  cursor="hand2", padx=10, pady=3,
                                  command=lambda: self.copy_text(self._gateway_url(), self.btn_copy))
        self.btn_copy.grid(row=0, column=1, sticky="e")
        self._bind_hover_keep(self.btn_copy, PANEL_HOVER, BORDER)

        # 三格指标卡
        metrics = tk.Frame(body, bg=BG)
        metrics.grid(row=2, column=0, sticky="ew", padx=26, pady=(10, 0))
        for i in range(3):
            metrics.grid_columnconfigure(i, weight=1, uniform="m")
        self.mv_total = self._metric_card(metrics, 0, "今日请求")
        self.mv_rate = self._metric_card(metrics, 1, "成功率")
        self.mv_channels = self._metric_card(metrics, 2, "渠道健康")

        # 主按钮 + 次按钮
        btns = tk.Frame(body, bg=BG)
        btns.grid(row=3, column=0, sticky="ew", padx=26, pady=(16, 0))
        btns.grid_columnconfigure(0, weight=1, uniform="b")
        btns.grid_columnconfigure(1, weight=1, uniform="b")
        self.btn_panel = tk.Button(btns, text="打开管理面板", font=(FONT, 11, "bold"),
                                   bg=ACCENT, fg="#fff", activebackground=ACCENT2, activeforeground="#fff",
                                   relief="flat", cursor="hand2", pady=10,
                                   command=self.open_dashboard)
        self.btn_panel.grid(row=0, column=0, columnspan=2, sticky="ew")
        self._bind_hover_keep(self.btn_panel, ACCENT, ACCENT2)
        self.btn_copy_gw = tk.Button(btns, text="复制网关地址", font=(FONT, 10), bg=PANEL, fg=TEXT,
                                     activebackground=PANEL_HOVER, activeforeground=TEXT, relief="flat",
                                     cursor="hand2", pady=8,
                                     command=lambda: self.copy_text(self._gateway_url(), self.btn_copy_gw))
        self.btn_copy_gw.grid(row=1, column=0, sticky="ew", pady=(10, 0), padx=(0, 5))
        self._bind_hover_keep(self.btn_copy_gw, PANEL, PANEL_HOVER)
        self.btn_toggle = tk.Button(btns, text="停止服务", font=(FONT, 10), bg=PANEL, fg=TEXT,
                                    activebackground=PANEL_HOVER, activeforeground=TEXT, relief="flat",
                                    cursor="hand2", pady=8, command=self.toggle_server)
        self.btn_toggle.grid(row=1, column=1, sticky="ew", pady=(10, 0), padx=(5, 0))
        self._bind_hover_keep(self.btn_toggle, PANEL, PANEL_HOVER)

        # 勾选项
        opts = tk.Frame(body, bg=BG)
        opts.grid(row=4, column=0, sticky="ew", padx=26, pady=(14, 0))
        self.var_tray = tk.BooleanVar(value=bool(self.st.settings.get("tray_on_close", False)))
        self.var_start_min = tk.BooleanVar(value=bool(self.st.settings.get("start_minimized", False)))
        self.var_autostart = tk.BooleanVar(value=get_autostart())
        tk.Checkbutton(opts, text="关闭窗口时最小化到托盘（服务继续运行）", variable=self.var_tray,
                       command=self.save_opts, bg=BG, fg=TEXT, selectcolor=BG2,
                       activebackground=BG, activeforeground=TEXT,
                       font=(FONT, 9), cursor="hand2").pack(anchor="w", pady=1)
        tk.Checkbutton(opts, text="启动时不显示主窗口，只显示托盘图标", variable=self.var_start_min,
                       command=self.save_opts, bg=BG, fg=TEXT, selectcolor=BG2,
                       activebackground=BG, activeforeground=TEXT,
                       font=(FONT, 9), cursor="hand2").pack(anchor="w", pady=1)
        tk.Checkbutton(opts, text="开机自动启动", variable=self.var_autostart,
                       command=self.save_opts, bg=BG, fg=TEXT, selectcolor=BG2,
                       activebackground=BG, activeforeground=TEXT,
                       font=(FONT, 9), cursor="hand2").pack(anchor="w", pady=1)

        # 页脚：退出 + 数据目录
        foot = tk.Frame(body, bg=BG)
        foot.grid(row=5, column=0, sticky="ew", padx=26, pady=(14, 12))
        foot.grid_columnconfigure(0, weight=1)
        data_line = tk.Label(foot, text=f"数据目录: {store_mod.data_dir()}", font=(FONT, 8),
                             fg=MUTED, bg=BG, anchor="w")
        data_line.grid(row=0, column=0, sticky="w")
        self.btn_data = tk.Button(foot, text="打开数据目录", font=(FONT, 8), bg=BG, fg=ACCENT2,
                                  activebackground=BG, activeforeground=TEXT, relief="flat",
                                  cursor="hand2", bd=0, highlightthickness=0, command=self.open_data_dir)
        self.btn_data.grid(row=0, column=1, sticky="e")
        self.btn_exit = tk.Button(foot, text="退出程序", font=(FONT, 9), bg=BG, fg=ERR,
                                  activebackground=BG2, activeforeground=ERR, relief="flat",
                                  cursor="hand2", bd=0, highlightthickness=0, command=self.quit_all)
        self.btn_exit.grid(row=0, column=2, sticky="e", padx=(12, 0))

        self.root.after(1500, self._refresh_dash)  # 之后由 _refresh_dash 每 30 秒自续

    def _bind_hover_keep(self, widget, normal_bg, hover_bg):
        """hover 只改背景，不覆盖按钮自身可能的临时文字/禁用态。"""
        widget.bind("<Enter>", lambda e: widget.config(bg=hover_bg) if str(widget["state"]) != "disabled" else None)
        widget.bind("<Leave>", lambda e: widget.config(bg=normal_bg))

    def _metric_card(self, parent, col, caption):
        card = self._card(parent)
        card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 5, 0 if col == 2 else 5))
        val = tk.Label(card, text="-", font=(FONT, 15, "bold"), fg=TEXT, bg=PANEL)
        val.pack(anchor="w", padx=12, pady=(8, 0))
        tk.Label(card, text=caption, font=(FONT, 8), fg=MUTED, bg=PANEL).pack(anchor="w", padx=12, pady=(0, 8))
        return val

    # ---------- 行为辅助 ----------
    def _gateway_url(self) -> str:
        return f"http://{self.host}:{self.port}/v1"

    def copy_text(self, text: str, btn=None):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
            if btn is not None:
                old = btn.cget("text")
                btn.config(text="已复制 ✓")

                def _reset():
                    try:
                        btn.config(text=old)
                    except Exception:
                        pass
                btn.after(1500, _reset)
        except Exception:
            pass

    def open_data_dir(self):
        try:
            d = store_mod.data_dir()
            os.makedirs(d, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(d)  # noqa: S606 - 打开本机数据目录
            else:
                webbrowser.open("file://" + d)
        except Exception:
            pass

    # ---------- 微缩仪表 ----------
    def _refresh_dash(self):
        if self._quitting:
            return
        try:
            t = self.st.today_stats()
            chans = self.st.config["channels"]
            enabled = sum(1 for c in chans if c.get("enabled", True))
            rate = f"{(t['success'] / t['total'] * 100):.0f}%" if t["total"] else "-"
            self.mv_total.config(text=str(t["total"]))
            self.mv_rate.config(text=rate)
            self.mv_channels.config(text=f"{enabled}/{len(chans)}")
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
            # D4：启动通知只在驻留托盘时提示一次（见 withdraw_to_tray），这里不再每次启动都弹
        except Exception as e:
            self._bg_error = f"{type(e).__name__}: {e}"

    def _poll_status(self):
        """状态轮询：整体 try/except 保护，确保循环永不中断。"""
        if self._quitting:
            return
        try:
            if self.runner.occupied:
                color, txt = WARN, "端口被占用（可能已有实例在运行）"
                url = f"http://127.0.0.1:{self.port}/v1"
                self.btn_toggle.config(text="重试启动", state="normal")
                self.btn_running.grid(row=0, column=2, padx=(0, 10), pady=(10, 0))
            elif self.runner.running:
                color, txt = OK, "服务运行中"
                url = f"http://{self.host}:{self.port}/v1"
                self.btn_toggle.config(text="停止服务", state="normal")
                self.btn_running.grid_remove()
            elif getattr(self, "_bg_error", None):
                color, txt = ERR, f"服务启动失败：{self._bg_error[:60]}"
                url = ""
                self.btn_toggle.config(text="重试启动", state="normal")
                self.btn_running.grid_remove()
            else:
                color, txt = (ERR if self._started_once else MUTED), "服务已停止"
                url = ""
                self.btn_toggle.config(text="启动服务", state="normal")
                self.btn_running.grid_remove()
            self.lbl_status.config(text=txt, fg=color)
            self.lbl_url.config(text=url)
            self._draw_dot(color)
        except Exception:
            pass  # 任何 UI 异常不中断轮询
        if not self._quitting:
            self.root.after(800, self._poll_status)

    def _draw_dot(self, color):
        c = self.canvas_dot
        c.delete("all")
        c.create_oval(2, 2, 14, 14, fill=color, outline="")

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
        # 勾选「启动时只显示托盘图标」时顺手打开「关闭时最小化到托盘」，
        # 避免从托盘恢复主窗口后点关闭反而直接退出服务
        if self.var_start_min.get() and not self.var_tray.get():
            self.var_tray.set(True)
        self.st.update_settings({
            "tray_on_close": bool(self.var_tray.get()),
            "start_minimized": bool(self.var_start_min.get()),
        })
        set_autostart(bool(self.var_autostart.get()))

    def on_close(self):
        if self.var_tray.get():
            self.withdraw_to_tray()
        else:
            self.quit_all()

    # ---------- 托盘（线程安全） ----------
    def _enqueue_ui(self, event: str):
        """托盘线程 → UI 线程：只投递事件，所有 Tk 操作统一由 _pump_ui_events 在主线程执行。"""
        try:
            self._ui_events.put_nowait(event)
        except Exception:
            pass

    def _pump_ui_events(self):
        if self._quitting:
            return
        try:
            while True:
                ev = self._ui_events.get_nowait()
                if ev == "show":
                    self._restore()
                elif ev == "hide":
                    self.withdraw_to_tray()
                elif ev == "tray_fail":
                    self._on_tray_failed()
                elif ev == "quit":
                    self.quit_all()
                    return
        except queue.Empty:
            pass
        if not self._quitting:
            self.root.after(50, self._pump_ui_events)

    def withdraw_to_tray(self):
        if self.tray is None:
            self.tray = TrayApp(self.port,
                                on_show=lambda: self._enqueue_ui("show"),
                                on_quit=lambda: self._enqueue_ui("quit"),
                                on_hide=lambda: self._enqueue_ui("hide"),
                                on_fail=lambda: self._enqueue_ui("tray_fail"))
            if not self.tray.start():
                # 托盘不可用：不要藏窗口，否则会变成找不到的无界面进程
                self.tray = None
                try:
                    self.root.deiconify()
                except Exception:
                    pass
                return
            # 图标尚未就绪时由 TrayApp 暂存，图标显示后再弹；调用本身不阻塞
            self.tray.notify("API砖家仍在后台运行", "服务继续运行，点击托盘图标可恢复主窗口。")
        self.root.withdraw()

    def _on_tray_failed(self):
        """托盘线程创建图标失败：重新显示主窗口，避免无界面驻留。"""
        self.tray = None
        self._restore()

    def _restore(self):
        try:
            self.root.deiconify()
            try:
                self.root.state("normal")
            except Exception:
                pass
            # 还原后重设保存的几何，避免 Windows 把窗口缩成标题栏
            self._reapply_geometry(immediate=True)
            self.root.lift()
            self.root.attributes("-topmost", True)
            if self._flash_after:
                try:
                    self.root.after_cancel(self._flash_after)
                except Exception:
                    pass
            self._flash_after = self.root.after(
                250, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except Exception:
            pass

    def quit_all(self):
        self._quitting = True
        # 退出前保存窗口几何
        try:
            if self._last_normal_geom:
                self.st.update_settings({"window_geometry": format_geometry(*self._last_normal_geom)})
        except Exception:
            pass
        try:
            self.runner.stop()
        except Exception:
            pass
        try:
            if self.tray and self.tray.icon:
                self.tray.icon.stop()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def run(self):
        self.root.mainloop()