# -*- coding: utf-8 -*-
"""API砖家 Launcher —— 根目录入口。

打包后为 API-Expert.exe，负责定位并启动 Program/ZhuanJia.exe。
便携化布局：
  API砖家/
  ├── API-Expert.exe        ← 本 launcher
  ├── portable              ← 标志文件（激活便携模式）
  ├── Program/
  │   └── ZhuanJia/         ← 主程序 onedir 目录
  │       └── ZhuanJia.exe
  └── Data/                 ← 用户数据（自动创建）
"""
import os
import subprocess
import sys


def _find_main_exe(root: str):
    """按便携布局查找主程序 ZhuanJia.exe，找不到返回 None。

    标准布局（build_exe.ps1 / GitHub Actions 产物）：
      <root>/Program/ZhuanJia/ZhuanJia.exe   ← onedir 主程序目录
    兼容旧/扁平布局：
      <root>/Program/ZhuanJia.exe、<root>/ZhuanJia.exe、<root>/ZhuanJia/ZhuanJia.exe
    """
    for rel in (
        ("Program", "ZhuanJia", "ZhuanJia.exe"),
        ("Program", "ZhuanJia.exe"),
        ("ZhuanJia.exe",),
        ("ZhuanJia", "ZhuanJia.exe"),
    ):
        p = os.path.join(root, *rel)
        if os.path.isfile(p):
            return p
    return None


def _error_box(text: str, title: str = "API砖家 Launcher — 错误"):
    """弹出 Windows 错误框；失败时退化到 stderr（绝不因提示本身再抛异常）。"""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)  # 0x10 = MB_ICONERROR
            return
    except Exception:
        pass
    try:
        if sys.stderr:
            print(f"{title}: {text}", file=sys.stderr)
    except Exception:
        pass


def main():
    # launcher 所在目录 = 便携根
    if getattr(sys, "frozen", False):
        root = os.path.dirname(sys.executable)
    else:
        root = os.path.dirname(os.path.abspath(__file__))

    # 开发态：直接运行 backend.main
    if not getattr(sys, "frozen", False) and os.path.isdir(os.path.join(root, "backend")):
        from backend.main import main as app_main
        app_main()
        return

    # 生产态：定位主程序 ZhuanJia.exe（标准布局 Program/ZhuanJia/ZhuanJia.exe）
    main_exe = _find_main_exe(root)

    if not main_exe:
        _error_box(
            f"找不到主程序 ZhuanJia.exe\n\n期望位置：\n  {os.path.join(root, 'Program', 'ZhuanJia', 'ZhuanJia.exe')}\n"
            f"  {os.path.join(root, 'Program', 'ZhuanJia.exe')}\n  或 {os.path.join(root, 'ZhuanJia.exe')}\n\n"
            "请确认解压时保留了完整的目录结构（API-Expert.exe 需与 Program 文件夹放在同一目录）。"
        )
        sys.exit(1)

    # 构造参数：去掉 launcher 自己的 exe 路径，保留其余参数
    args = [main_exe] + sys.argv[1:]

    # 便携模式：设置环境变量确保数据目录在便携根
    env = os.environ.copy()
    env["ZHUANJIA_DATA_DIR"] = os.path.join(root, "Data")

    # 与主程序同等待遇：不阻塞 launcher 窗口（主程序自身是 GUI）
    DETACHED_PROCESS = 0x00000008
    CREATE_NO_WINDOW = 0x08000000

    try:
        subprocess.Popen(
            args,
            cwd=os.path.dirname(main_exe),
            env=env,
            creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except Exception as e:
        _error_box(f"启动失败：\n{e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
