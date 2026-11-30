from __future__ import annotations
from datetime import datetime
from time import perf_counter
import cv2
import os
import numpy as np
from .geometry import fit_inner_circle
from .instances import choose
from .direction import evaluate_direction
from .visualize import draw
from . import sector_vote


def _keep_candidates_in_target_zone(items, cx, cy, radius, dx_ratio, dy_ratio, width_ratio, height_ratio):
    if radius <= 0:
        return []
    zone_cx = float(cx) + float(dx_ratio) * float(radius)
    zone_cy = float(cy) + float(dy_ratio) * float(radius)
    half_width = float(width_ratio) * float(radius) / 2.0
    half_height = float(height_ratio) * float(radius) / 2.0
    kept = [
        item for item in items
        if abs(float(item["center"][0]) - zone_cx) <= half_width
        and abs(float(item["center"][1]) - zone_cy) <= half_height
    ]
    # Top1只有一个物理限位特征。同一位置的低分重复候选只保留最可信的一个。
    kept.sort(key=lambda item: (
        -float(item["confidence"]),
        ((float(item["center"][0]) - zone_cx) ** 2 + (float(item["center"][1]) - zone_cy) ** 2) ** 0.5,
    ))
    return kept[:1]


def _crop_rect(image, cx, cy, radius, width_ratio, height_ratio):
    """以给定的圆归一化中心保留Top1送模ROI，并在原始尺寸上屏蔽ROI外的物料。

    模型在原图尺度上训练。直接把窄高ROI缩放后送模会改变限位孔的像素尺度，
    现场图会因此漏检；保留原始画布尺寸可以同时完成区域过滤和尺度保持。
    """
    width = max(1, round(float(width_ratio) * radius))
    height = max(1, round(float(height_ratio) * radius))
    x1 = round(float(cx) - (width - 1) / 2.0)
    y1 = round(float(cy) - (height - 1) / 2.0)
    x2, y2 = x1 + width - 1, y1 + height - 1
    masked = np.zeros_like(image)
    sx1, sy1 = max(0, x1), max(0, y1)
    sx2, sy2 = min(image.shape[1], x2 + 1), min(image.shape[0], y2 + 1)
    if sx2 > sx1 and sy2 > sy1:
        masked[sy1:sy2, sx1:sx2] = image[sy1:sy2, sx1:sx2]
    return masked, (x1, y1, x2, y2)


def process_one(model, image_path, output, args, recipe=0):
    if recipe == 2:
        return sector_vote.process_one(model, image_path, output, args)
    """给历史 evaluate 接口补充圆心 cy，再复用原有推理、绘图和落盘流程。"""
    started = perf_counter()
    cv2.setNumThreads(max(1, min(4, os.cpu_count() or 1)))
    # 先复用迭代脚本的 fit、choose 等逻辑，但需要在 evaluate 前把 cy 传给选中实例。
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(image_path)
    decoded = perf_counter()
    cx, cy, radius, support = fit_inner_circle(image)
    circle_fitted = perf_counter()
    circle_ratio = radius / max(1, image.shape[1])
    min_ratio = float(getattr(args, "algorithm1_circle_radius_ratio_min", 0.095))
    max_ratio = float(getattr(args, "algorithm1_circle_radius_ratio_max", 0.105))
    circle_gate_result = None
    if radius <= 0 or support < 0.80:
        circle_gate_result = {
            "class_name": "NONE",
            "result": "NG",
            "angle": "",
            "reason": f"未检出目标（内圆拟合支持率不足：{support:.3f}）",
            "circle_valid": False,
        }
    else:
        if not min_ratio <= circle_ratio <= max_ratio:
            circle_gate_result = {
                "class_name": "MIXED",
                "result": "NG",
                "angle": "",
                "reason": f"混料（内圆半径比例{circle_ratio:.4f}不在Top1允许范围{min_ratio:.4f}~{max_ratio:.4f}）",
                "circle_valid": True,
            }
    if circle_gate_result is not None:
        final = {
            **circle_gate_result,
            "rule": "circle_gate",
            "circle_support": support,
            "circle": {"cx": cx, "cy": cy, "radius": radius},
            "circle_radius_ratio": circle_ratio,
            "circle_radius_ratio_min": min_ratio,
            "circle_radius_ratio_max": max_ratio,
            "image": image_path.name,
            "source": str(image_path),
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "instance_count_raw": 0,
            "instance_count": 0,
            "model_skipped": True,
        }
        decided = perf_counter()
        output.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(output), draw(image, cx, cy, radius, support, None, [], final), [cv2.IMWRITE_JPEG_QUALITY, 92]):
            raise OSError(f"结果图保存失败：{output}")
        final["timings_ms"] = {
            "image_decode": round((decoded - started) * 1000, 1),
            "circle_fit": round((circle_fitted - decoded) * 1000, 1),
            "center_crop": 0.0,
            "onnx_predict": 0.0,
            "decision": round((decided - circle_fitted) * 1000, 1),
            "overlay_save": round((perf_counter() - decided) * 1000, 1),
        }
        return final
    crop_started = perf_counter()
    target_zone = {
        "center_dx_ratio": float(getattr(args, "algorithm1_candidate_zone_dx_ratio", 1.32)),
        "center_dy_ratio": float(getattr(args, "algorithm1_candidate_zone_dy_ratio", -0.94)),
        "width_ratio": float(getattr(args, "algorithm1_candidate_zone_width_ratio", 0.90)),
        "height_ratio": float(getattr(args, "algorithm1_candidate_zone_height_ratio", 0.70)),
    }
    target_cx = float(cx) + target_zone["center_dx_ratio"] * float(radius)
    target_cy = float(cy) + target_zone["center_dy_ratio"] * float(radius)
    # Top1小红框直接作为送模区；区域外补黑，保留原图像素尺度和画布尺寸。
    model_image, crop_rect = _crop_rect(
        image,
        target_cx,
        target_cy,
        radius,
        target_zone["width_ratio"],
        target_zone["height_ratio"],
    )
    crop_width_ratio = target_zone["width_ratio"]
    crop_height_ratio = target_zone["height_ratio"]
    crop_ms = (perf_counter() - crop_started) * 1000

    def mask_in_target_zone(box):
        center_x = float((box[0] + box[2]) / 2)
        center_y = float((box[1] + box[3]) / 2)
        half_width = target_zone["width_ratio"] * float(radius) / 2
        half_height = target_zone["height_ratio"] * float(radius) / 2
        return abs(center_x - target_cx) <= half_width and abs(center_y - target_cy) <= half_height

    result = model.predict(
        source=model_image,
        imgsz=args.imgsz,
        conf=args.conf,
        device=args.device,
        verbose=False,
        class_confidence={
            0: getattr(args, "algorithm1_class_confidence", {}).get("top1大L", getattr(args, "algorithm1_target_confidence", args.algorithm1_top1_confidence)),
            1: getattr(args, "algorithm1_class_confidence", {}).get("top1大R", getattr(args, "algorithm1_target_confidence", args.algorithm1_top1_confidence)),
            2: getattr(args, "algorithm1_class_confidence", {}).get("top1小L", getattr(args, "algorithm1_target_confidence", args.algorithm1_top1_confidence)),
            3: getattr(args, "algorithm1_class_confidence", {}).get("top1小R", getattr(args, "algorithm1_target_confidence", args.algorithm1_top1_confidence)),
            4: getattr(args, "algorithm1_class_confidence", {}).get("top2", args.algorithm1_top2_confidence),
        },
        max_candidates=args.algorithm1_max_candidates,
        mask_filter=mask_in_target_zone,
    )[0]
    inferred = perf_counter()
    raw_items = list(result.items)
    result.items = _keep_candidates_in_target_zone(
        raw_items,
        cx,
        cy,
        radius,
        target_zone["center_dx_ratio"],
        target_zone["center_dy_ratio"],
        target_zone["width_ratio"],
        target_zone["height_ratio"],
    )
    selected, items, rule = choose(result)
    if selected is not None:
        selected["circle_cy"] = cy
    final = evaluate_direction(selected, cx, args.tolerance * radius)
    final["circle_valid"] = bool(radius > 0 and support >= 0.80)
    if not final["circle_valid"]:
        final.update(result="NG", angle="", reason=f"内圆定位异常，拟合支持率不足（{support:.3f}）")
    final["rule"] = rule
    final["circle_support"] = support
    final["image"] = image_path.name
    final["source"] = str(image_path)
    final["created_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    final["circle"] = {"cx": cx, "cy": cy, "radius": radius}
    final["circle_radius_ratio"] = circle_ratio
    final["circle_radius_ratio_min"] = min_ratio
    final["circle_radius_ratio_max"] = max_ratio
    final["model_crop"] = {
        "x1": crop_rect[0], "y1": crop_rect[1], "x2": crop_rect[2], "y2": crop_rect[3],
        "width": crop_rect[2] - crop_rect[0] + 1,
        "height": crop_rect[3] - crop_rect[1] + 1,
    }
    final["model_input"] = {
        "width": int(image.shape[1]),
        "height": int(image.shape[0]),
        "outside_roi_fill": "black",
        "crop_center": {"cx": target_cx, "cy": target_cy},
        "crop_center_offset_from_circle_px": {
            "x": round(target_cx - float(cx), 3),
            "y": round(target_cy - float(cy), 3),
        },
    }
    final["algorithm1_crop_width_ratio"] = crop_width_ratio
    final["algorithm1_crop_height_ratio"] = crop_height_ratio
    final["algorithm1_candidate_zone"] = {
        **target_zone,
        "center": {
            "cx": target_cx,
            "cy": target_cy,
        },
        "candidate_count_after_zone": len(items),
    }
    final["instance_count_raw"] = len(raw_items)
    final["instance_count"] = len(items)
    decided = perf_counter()
    output.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(output), draw(image, cx, cy, radius, support, selected, items, final, crop_rect), [cv2.IMWRITE_JPEG_QUALITY, 92]):
        raise OSError(f"结果图保存失败：{output}")
    final["timings_ms"] = {
        "image_decode": round((decoded - started) * 1000, 1),
        "circle_fit": round((circle_fitted - decoded) * 1000, 1),
        "center_crop": round(crop_ms, 1),
        "onnx_predict": round((inferred - circle_fitted) * 1000 - crop_ms, 1),
        "decision": round((decided - inferred) * 1000, 1),
        "overlay_save": round((perf_counter() - decided) * 1000, 1),
    }
    return final
