from __future__ import annotations

"""Windows 工位4叠加图的 Unicode 文字渲染入口。

OpenCV Hershey 字体不支持中文；这里用随运行环境可验证的 Pillow 和系统 CJK
字体绘制，再转回 OpenCV BGR，避免各算法各自处理编码和字体。
"""

from pathlib import Path
import os

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _font_path() -> Path:
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    candidates = [
        windir / "Fonts" / "msyh.ttc",
        windir / "Fonts" / "simhei.ttf",
        windir / "Fonts" / "simsun.ttc",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError("未找到可绘制中文的 Windows 字体（需要 msyh.ttc、simhei.ttf 或 simsun.ttc）。")


def draw_text_bgr(
    image: np.ndarray,
    text: str,
    xy: tuple[int, int],
    color_bgr: tuple[int, int, int],
    size: int,
    stroke: int = 0,
    stroke_bgr: tuple[int, int, int] = (0, 0, 0),
) -> np.ndarray:
    if image is None or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("draw_text_bgr需要BGR三通道图像。")
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    canvas = Image.fromarray(rgb)
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.truetype(str(_font_path()), int(size), index=0)
    draw.text(
        (int(xy[0]), int(xy[1])),
        str(text),
        font=font,
        fill=tuple(int(v) for v in color_bgr[::-1]),
        stroke_width=int(stroke),
        stroke_fill=tuple(int(v) for v in stroke_bgr[::-1]),
    )
    return cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2BGR)
