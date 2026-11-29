# -*- coding: utf-8 -*-
"""API砖家 Launcher —— 根目录入口。

打包后为 API-Expert.exe，负责定位并启动 Program/ZhuanJia.exe。
便携化布局：
  API砖家/
  ├── API-Expert.exe        ← 本 launcher
  ├── portable              ← 标志文件（激活便携模式）
  ├── Program/
  │   └── ZhuanJia.exe
  └── Data/                 ← 用户数据（自动创建）
"""
import os
import subprocess
import sys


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

    # 生产态：定位 Program/ZhuanJia.exe
    program_dir = os.path.join(root, "Program")
    main_exe = os.path.join(program_dir, "ZhuanJia.exe")

    if not os.path.isfile(main_exe):
        # 回退：允许 exe 直接在根目录
        main_exe = os.path.join(root, "ZhuanJia.exe")

    if not os.path.isfile(main_exe):
        import ctypes
        ctypes.MessageBoxW(
            0,
            f"找不到主程序 ZhuanJia.exe\n\n期望位置：\n  {os.path.join(root, 'Program', 'ZhuanJia.exe')}\n  或 {os.path.join(root, 'ZhuanJia.exe')}",
            "API砖家 Launcher — 错误",
            0x10,  # MB_ICONERROR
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
        import ctypes
        ctypes.MessageBoxW(0, f"启动失败：\n{e}", "API砖家 Launcher — 错误", 0x10)
        sys.exit(1)


if __name__ == "__main__":
    main()
