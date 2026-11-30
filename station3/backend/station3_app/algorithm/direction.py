from __future__ import annotations
import math
from .instances import NAMES

def evaluate_direction(selected: dict[str, object] | None, cx: float, tolerance: float) -> dict[str, object]:
    """按物料类型输出方向；Top1只允许限位孔位于内圆正右侧，Top2保留三扇区方向。

    图像坐标中 x 向右、y 向下。以圆心正上方为机械 0°，按顺时针
    方向增加角度；三个方向中心为 0°、120°、240°，每个中心各取
    ±60° 扇区：
      - 正上方基准扇区 -> 0°
      - 右下/下方基准扇区 -> 120°
      - 左上/左侧基准扇区 -> 240°
    Top2在配方2下识别正确时输出OK和方向角；只有未检出或配方不匹配时才输出NG。
    """
    if selected is None:
        return {"class_name": "NONE", "result": "NG", "angle": "", "reason": "未检出目标"}

    cls = int(selected["class_id"])
    name = NAMES[cls]
    if cls == 4:
        x, y = selected["center"]
        dx = float(x - cx)
        # evaluate 的历史接口只有 cx；Top2 需要 cy，因此由 process_one 注入。
        cy = float(selected.get("circle_cy", 0.0))
        dy = float(y - cy)
        if math.hypot(dx, dy) <= max(1.0, tolerance):
            return {"class_name": name, "result": "NG", "angle": "", "reason": "Top2字符中心过于接近圆心，无法分区"}
        # 以圆心正上方为0°，顺时针计算：atan2(dx, -dy)。
        # 图像极角31°（右下）会得到约121°，因此归入机械120°。
        clockwise = (math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0
        if clockwise >= 330.0 or clockwise < 90.0:
            sector, angle, sector_name = 1, 30, "扇区1（330°~90°，中心30°）"
        elif clockwise < 210.0:
            sector, angle, sector_name = 2, 150, "扇区2（90°~210°，中心150°）"
        else:
            sector, angle, sector_name = 3, 270, "扇区3（210°~330°，中心270°）"
        return {
            "class_name": name,
            "result": "NG",
            "angle": angle,
            "sector": sector,
            "reason": f"Top2字符中心位于{sector_name}，顺时针角={clockwise:.1f}°，相对圆心(dx={dx:.1f},dy={dy:.1f})",
        }

    if cls != 3:
        return {"class_name": name, "result": "NG", "angle": "", "reason": "不是允许的top1小r"}

    x, _ = selected["center"]
    delta = float(x - cx)
    if abs(delta) <= tolerance:
        return {"class_name": name, "result": "NG", "angle": "", "reason": f"中心落在竖直分界容差内 delta={delta:.1f}"}
    if delta < 0:
        return {"class_name": name, "result": "NG", "angle": "", "reason": f"限位孔位于圆心左侧，非正右方 delta={delta:.1f}"}
    return {"class_name": name, "result": "OK", "angle": 0, "reason": f"限位孔位于圆心正右方 delta={delta:.1f}"}
