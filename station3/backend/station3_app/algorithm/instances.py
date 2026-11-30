from __future__ import annotations
import cv2
import numpy as np

NAMES = ("top1大L", "top1大R", "top1小L", "top1小R", "top2")
SHORT = ("T1-L", "T1-R", "T1-l", "T1-r", "TOP2")

def polygon_center(poly: np.ndarray) -> tuple[float, float]:
    moments = cv2.moments(np.asarray(poly, dtype=np.float32).reshape(-1, 1, 2))
    if abs(moments["m00"]) > 1e-6:
        return moments["m10"] / moments["m00"], moments["m01"] / moments["m00"]
    point = np.mean(poly, axis=0)
    return float(point[0]), float(point[1])

def choose(result: object) -> tuple[dict[str, object] | None, list[dict[str, object]], str]:
    direct_items = getattr(result, "items", None)
    if direct_items is not None:
        all_items = list(direct_items)
        top2 = [item for item in all_items if item["class_id"] == 4]
        selected = max(top2, key=lambda item: item["confidence"]) if top2 else (max(all_items, key=lambda item: item["confidence"]) if all_items else None)
        return selected, all_items, "Top2优先" if top2 else "最高置信度"
    boxes = getattr(result, "boxes", None)
    masks = getattr(result, "masks", None)
    if boxes is None or len(boxes) == 0:
        return None, [], "未检出"
    polygons = masks.xy if masks is not None else [None] * len(boxes)
    all_items = []
    for i in range(len(boxes)):
        cls = int(boxes.cls[i].item())
        poly = None if polygons[i] is None else np.asarray(polygons[i], dtype=np.float32)
        center = polygon_center(poly) if poly is not None else tuple(((boxes.xyxy[i, 0:2] + boxes.xyxy[i, 2:4]) / 2).cpu().numpy())
        all_items.append({"class_id": cls, "confidence": float(boxes.conf[i].item()), "polygon": poly, "center": center})
    top2 = [item for item in all_items if item["class_id"] == 4]
    selected = max(top2, key=lambda item: item["confidence"]) if top2 else max(all_items, key=lambda item: item["confidence"])
    rule = "Top2优先" if top2 else "最高置信度"
    return selected, all_items, rule
