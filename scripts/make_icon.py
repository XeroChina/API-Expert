# -*- coding: utf-8 -*-
"""生成 API砖家 应用图标 assets/zhuanjia.ico（多尺寸，砖块+路由意象）。"""
import os
import sys

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def draw(size: int) -> Image.Image:
    s = size * 4  # 超采样抗锯齿
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 深空底：深蓝→紫渐变
    for y in range(s):
        t = y / s
        r = int(14 + 40 * t)
        g = int(16 + 22 * t)
        b = int(35 + 60 * t)
        d.line([(0, y), (s, y)], fill=(r, g, b, 255))
    mask = Image.new("L", (s, s), 0)
    dm = ImageDraw.Draw(mask)
    dm.rounded_rectangle([0, 0, s - 1, s - 1], radius=s // 5, fill=255)
    img.putalpha(mask)
    # 两块砖（砖红渐变）+ 连接线（路由）
    brick1 = [(s * 0.12, s * 0.38), (s * 0.46, s * 0.66)]
    brick2 = [(s * 0.54, s * 0.38), (s * 0.88, s * 0.66)]
    for i in range(int(s * 0.28)):
        t = i / (s * 0.28)
        col = (int(176 + 50 * t), int(78 + 45 * t), int(56 + 35 * t), 255)
        y0 = brick1[0][1] + i
        y1 = brick1[1][1] + i - int(s * 0.28) + 2
        d.line([(brick1[0][0], y0), (brick1[1][0], y0)], fill=col)
        d.line([(brick2[0][0], y0), (brick2[1][0], y0)], fill=col)
    # 砖块圆角感：盖一层底色描边
    d.rounded_rectangle([brick1[0][0], brick1[0][1], brick1[1][0], brick1[1][1]],
                        radius=s // 16, outline=(255, 220, 195, 200), width=max(1, s // 64))
    d.rounded_rectangle([brick2[0][0], brick2[0][1], brick2[1][0], brick2[1][1]],
                        radius=s // 16, outline=(255, 220, 195, 200), width=max(1, s // 64))
    # 路由线：上方输入 → 两块砖（分流）
    lw = max(2, s // 20)
    d.line([(s * 0.29, s * 0.16), (s * 0.29, s * 0.38)], fill=(99, 102, 241, 255), width=lw)
    d.line([(s * 0.71, s * 0.16), (s * 0.71, s * 0.38)], fill=(34, 211, 238, 255), width=lw)
    d.line([(s * 0.29, s * 0.16), (s * 0.71, s * 0.16)], fill=(99, 102, 241, 255), width=lw)
    rad = s // 18
    d.ellipse([s * 0.29 - rad, s * 0.16 - rad, s * 0.29 + rad, s * 0.16 + rad], fill=(139, 92, 246, 255))
    d.ellipse([s * 0.71 - rad, s * 0.16 - rad, s * 0.71 + rad, s * 0.16 + rad], fill=(34, 211, 238, 255))
    return img.resize((size, size), Image.LANCZOS)


def main():
    out_dir = os.path.join(ROOT, "assets")
    os.makedirs(out_dir, exist_ok=True)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    imgs = [draw(x) for x in sizes]
    out = os.path.join(out_dir, "zhuanjia.ico")
    imgs[-1].save(out, format="ICO", sizes=[(x, x) for x in sizes], append_images=imgs[:-1])
    draw(64).save(os.path.join(out_dir, "tray.png"))
    print("icon ->", out)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
