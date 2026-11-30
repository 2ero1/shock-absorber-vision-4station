from __future__ import annotations
from pathlib import Path
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from .instances import NAMES
from . import geometry

def chinese_font(size: int) -> ImageFont.FreeTypeFont | None:
    for path in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc"):
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                pass
    return None

def draw_base(image: np.ndarray, cx: float, cy: float, radius: float, support: float,
         selected: dict[str, object] | None, items: list[dict[str, object]], final: dict[str, object],
         crop_rect: tuple[int, int, int, int] | None = None) -> np.ndarray:
    out = image.copy()
    if crop_rect is not None:
        x1, y1, x2, y2 = crop_rect
        cv2.rectangle(out, (x1, y1), (x2, y2), (0, 0, 255), 12, cv2.LINE_AA)
    cv2.circle(out, (round(cx), round(cy)), round(radius), (0, 255, 255), 12, cv2.LINE_AA)
    cv2.drawMarker(out, (round(cx), round(cy)), (255, 0, 255), cv2.MARKER_CROSS, 80, 8)
    cv2.line(out, (round(cx), 0), (round(cx), out.shape[0] - 1), (255, 0, 255), 6, cv2.LINE_AA)
    zone = final.get("algorithm1_candidate_zone")
    if crop_rect is None and isinstance(zone, dict) and isinstance(zone.get("center"), dict):
        zone_center = zone["center"]
        zx = round(float(zone_center["cx"]))
        zy = round(float(zone_center["cy"]))
        half_width = round(float(zone["width_ratio"]) * radius / 2.0)
        half_height = round(float(zone["height_ratio"]) * radius / 2.0)
        cv2.rectangle(out, (zx - half_width, zy - half_height), (zx + half_width, zy + half_height), (0, 0, 255), 10, cv2.LINE_AA)
    for item in items:
        poly = item["polygon"]
        color = (0, 255, 0) if item is selected else (255, 160, 0)
        if poly is not None:
            points = np.round(poly).astype(np.int32).reshape(-1, 1, 2)
            cv2.polylines(out, [points], True, color, 12 if item is selected else 5, cv2.LINE_AA)
        x, y = item["center"]
        cv2.circle(out, (round(x), round(y)), 18, color, -1, cv2.LINE_AA)
    label_font = chinese_font(48)
    if label_font is not None:
        pil = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
        painter = ImageDraw.Draw(pil)
        for item in items:
            x, y = item["center"]
            label_color = (0, 255, 0) if item is selected else (0, 160, 255)
            painter.text((round(x) + 20, round(y) - 35),
                         f"{NAMES[int(item['class_id'])]} {item['confidence']:.3f}",
                         font=label_font, fill=label_color, stroke_width=2, stroke_fill=(0, 0, 0))
        out = cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)
    else:
        for item in items:
            x, y = item["center"]
            cv2.putText(out, f"T{int(item['class_id']) + 1} {item['confidence']:.3f}",
                        (round(x) + 20, round(y)), cv2.FONT_HERSHEY_SIMPLEX, 1.8,
                        (0, 255, 0) if item is selected else (255, 160, 0), 5, cv2.LINE_AA)
    font = chinese_font(58)
    if font is not None:
        pil = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
        painter = ImageDraw.Draw(pil)
        text_color = (0, 220, 0) if final["result"] == "OK" else (230, 0, 0)
        lines = [f"内圆：cx={cx:.1f}，cy={cy:.1f}，R={radius:.1f}，支持率={support:.3f}",
                 f"类别：{final['class_name']}    判定：{final['result']}    角度：{final['angle']}°",
                 f"说明：{final['reason']}"]
        for i, text in enumerate(lines):
            painter.text((35, 35 + i * 75), text, font=font, fill=text_color, stroke_width=3, stroke_fill=(0, 0, 0))
        out = cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)
    else:
        lines = [f"inner circle cx={cx:.1f}, cy={cy:.1f}, R={radius:.1f}, support={support:.3f}",
                 f"class={NAMES[int(selected['class_id'])] if selected is not None else 'NONE'} | result={final['result']} | angle={final['angle']}",
                 "reason=see JSON/CSV"]
        for i, text in enumerate(lines):
            y = 80 + i * 70
            cv2.putText(out, text, (35, y), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (0, 0, 0), 8, cv2.LINE_AA)
            cv2.putText(out, text, (35, y), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (0, 255, 0) if final['result'] == 'OK' else (0, 0, 255), 4, cv2.LINE_AA)
    return out

def draw(image: np.ndarray, cx: float, cy: float, radius: float, support: float,
         selected: dict[str, object] | None, items: list[dict[str, object]],
         final: dict[str, object], crop_rect: tuple[int, int, int, int] | None = None) -> np.ndarray:
    out = draw_base(image, cx, cy, radius, support, selected, items, final, crop_rect)
    if geometry._DEBUG_POINTS is not None:
        for x, y in np.round(geometry._DEBUG_POINTS).astype(np.int32):
            cv2.circle(out, (int(x), int(y)), 2, (255, 0, 0), -1, cv2.LINE_AA)
    font = chinese_font(46)
    if font is not None:
        from PIL import Image, ImageDraw
        pil = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
        painter = ImageDraw.Draw(pil)
        zone = final.get("algorithm1_candidate_zone")
        painter.text((35, 260), "拟合目标：Top1/Top2内嵌圆外缘（迭代拟合）",
                                 font=font, fill=(255, 180, 0), stroke_width=2,
                                 stroke_fill=(0, 0, 0))
        if crop_rect is not None:
            width_ratio = final.get("algorithm1_crop_width_ratio", "?")
            height_ratio = final.get("algorithm1_crop_height_ratio", "?")
            painter.text((35, 320), f"小红框：Top1直接送模区域（宽{width_ratio}R × 高{height_ratio}R，框外补黑保持原图尺寸）",
                         font=font, fill=(255, 120, 120), stroke_width=2, stroke_fill=(0, 0, 0))
        out = cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)
    return out
