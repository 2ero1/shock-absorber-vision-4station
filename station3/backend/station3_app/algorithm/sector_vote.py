from __future__ import annotations

from datetime import datetime
from pathlib import Path
from time import perf_counter
import math

import cv2
import numpy as np

from .geometry import fit_inner_circle


SECTORS = (1, 2, 3)
SECTOR_CENTERS = {1: 30, 2: 150, 3: 270}
# 物理检测框和显示角度保持原定义；结果寄存器使用现场要求的区域编号映射。
SECTOR_OUTPUT_ANGLES = SECTOR_CENTERS
SECTOR_OUTPUT_CODES = {1: 3, 2: 2, 3: 1}
SECTOR_NAMES = {
    1: "扇区1（中心30°）",
    2: "扇区2（中心150°）",
    3: "扇区3（中心270°）",
}

# 用户三张标注图中的绿色框。三个框只做旋转，不按单张图放大或缩小。
GREEN_BOX_U = (1.70, 2.65)
GREEN_BOX_V = (-0.68, 0.68)
WINDOW_U = GREEN_BOX_U
WINDOW_V = GREEN_BOX_V
DEFAULT_CENTER_CROP_RATIO = 2.65
TEXT_VOTE_U = (1.90, 2.40)
TEXT_VOTE_V = (-0.40, 0.40)


def _sector(angle: float) -> int:
    if angle >= 330.0 or angle < 90.0:
        return 1
    if angle < 210.0:
        return 2
    return 3


def _angle(cx: float, cy: float, x: float, y: float) -> float:
    return (math.degrees(math.atan2(x - cx, -(y - cy))) + 360.0) % 360.0


def _crop(image: np.ndarray, cx: float, cy: float, radius: float,
          ratio: float = DEFAULT_CENTER_CROP_RATIO) -> tuple[np.ndarray, tuple[int, int]]:
    """以中心圆为基准裁出黄色圈尺度的中心区域，越界部分用中值补边。"""
    half = max(1, round(float(ratio) * radius))
    x1, y1 = round(cx - half), round(cy - half)
    x2, y2 = round(cx + half), round(cy + half)
    size = 2 * half + 1
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    background = int(np.median(gray))
    canvas = np.full((size, size, 3), background, dtype=np.uint8)
    sx1, sy1 = max(0, x1), max(0, y1)
    sx2, sy2 = min(image.shape[1], x2 + 1), min(image.shape[0], y2 + 1)
    if sx2 > sx1 and sy2 > sy1:
        dx1, dy1 = sx1 - x1, sy1 - y1
        canvas[dy1:dy1 + sy2 - sy1, dx1:dx1 + sx2 - sx1] = image[sy1:sy2, sx1:sx2]
    return canvas, (x1, y1)


def _window_point(cx: float, cy: float, radius: float, u: float, v: float,
                 angle: float) -> tuple[float, float]:
    theta = math.radians(angle)
    radial = (math.sin(theta), -math.cos(theta))
    tangent = (math.cos(theta), math.sin(theta))
    return (
        cx + (u * radial[0] + v * tangent[0]) * radius,
        cy + (u * radial[1] + v * tangent[1]) * radius,
    )


def _window_polygon(cx: float, cy: float, radius: float, angle: float) -> np.ndarray:
    return np.float32([
        _window_point(cx, cy, radius, GREEN_BOX_U[0], GREEN_BOX_V[0], angle),
        _window_point(cx, cy, radius, GREEN_BOX_U[1], GREEN_BOX_V[0], angle),
        _window_point(cx, cy, radius, GREEN_BOX_U[1], GREEN_BOX_V[1], angle),
        _window_point(cx, cy, radius, GREEN_BOX_U[0], GREEN_BOX_V[1], angle),
    ])


def _warp_window(image: np.ndarray, cx: float, cy: float, radius: float,
                 angle: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    polygon = _window_polygon(cx, cy, radius, angle)
    width = max(320, round(float(np.linalg.norm(polygon[2] - polygon[1]))))
    height = max(320, round(float(np.linalg.norm(polygon[1] - polygon[0]))))
    destination = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    matrix = cv2.getPerspectiveTransform(polygon, destination)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    background = int(np.median(gray))
    roi = cv2.warpPerspective(image, matrix, (width, height),
                              borderValue=(background, background, background))
    return roi, np.linalg.inv(matrix), polygon


def _obb(poly: np.ndarray) -> tuple[np.ndarray, tuple[float, float]]:
    rect = cv2.minAreaRect(np.asarray(poly, dtype=np.float32))
    return cv2.boxPoints(rect).astype(np.float32), (float(rect[0][0]), float(rect[0][1]))


def _to_original(point: np.ndarray, inverse_matrix: np.ndarray | None,
                 offset: tuple[int, int]) -> tuple[float, float]:
    if inverse_matrix is not None:
        mapped = cv2.perspectiveTransform(point.reshape(1, 1, 2).astype(np.float32), inverse_matrix)[0, 0]
        return float(mapped[0] + offset[0]), float(mapped[1] + offset[1])
    return float(point[0] + offset[0]), float(point[1] + offset[1])


def _candidates(result: object, offset: tuple[int, int], cx: float, cy: float, radius: float,
                inverse_matrix: np.ndarray | None = None,
                source_sector: int | None = None) -> list[dict[str, object]]:
    direct_items = getattr(result, "items", None)
    if direct_items is None:
        return []
    candidates: list[dict[str, object]] = []
    for item in direct_items:
        if int(item["class_id"]) != 4:
            continue
        center_point = np.asarray(item.get("center", []), dtype=np.float32).reshape(-1, 2)
        if center_point.size == 0:
            continue
        center = _to_original(center_point[0], inverse_matrix, offset)
        poly = np.asarray(item.get("polygon", []), dtype=np.float32)
        if poly.size:
            if inverse_matrix is not None:
                poly = cv2.perspectiveTransform(poly.reshape(1, -1, 2), inverse_matrix)[0]
            poly[:, 0] += offset[0]
            poly[:, 1] += offset[1]
            obb, _ = _obb(poly)
        else:
            obb = np.float32([
                [center[0] - 1, center[1] - 1], [center[0] + 1, center[1] - 1],
                [center[0] + 1, center[1] + 1], [center[0] - 1, center[1] + 1],
            ])
        angle = _angle(cx, cy, center[0], center[1])
        theta = math.radians(source_sector and {1: 30, 2: 150, 3: 270}[source_sector] or angle)
        radial = np.asarray([math.sin(theta), -math.cos(theta)], dtype=np.float32)
        tangent = np.asarray([math.cos(theta), math.sin(theta)], dtype=np.float32)
        delta = np.asarray(center, dtype=np.float32) - np.asarray([cx, cy], dtype=np.float32)
        candidates.append({
            "confidence": float(item["confidence"]),
            "obb": obb.tolist(),
            "center": [center[0], center[1]],
            "angle": angle,
            "sector": int(source_sector if source_sector is not None else _sector(angle)),
            "box_u": float(delta @ radial / max(radius, 1.0)),
            "box_v": float(delta @ tangent / max(radius, 1.0)),
            "radius_ratio": float(math.hypot(center[0] - cx, center[1] - cy) / max(radius, 1.0)),
        })
    return candidates


def _vote(candidates: list[dict[str, object]], min_central_count_gap: int = 2,
          min_vote_score_gap: float = 0.5, structure_weight: float = 8.0) -> tuple:
    """固定框不变；综合置信度和候选在文字窗口内的结构覆盖评分。"""
    counts = {sector: 0 for sector in SECTORS}
    central_counts = {sector: 0 for sector in SECTORS}
    scores = {sector: 0.0 for sector in SECTORS}
    central_points = {sector: [] for sector in SECTORS}
    for item in candidates:
        sector = int(item["sector"])
        counts[sector] += 1
        u = float(item["box_u"])
        v = float(item["box_v"])
        if TEXT_VOTE_U[0] <= u <= TEXT_VOTE_U[1] and TEXT_VOTE_V[0] <= v <= TEXT_VOTE_V[1]:
            central_counts[sector] += 1
            scores[sector] += float(item["confidence"])
            central_points[sector].append((u, v))
    structure_scores = {sector: 0.0 for sector in SECTORS}
    vote_scores = {sector: scores[sector] for sector in SECTORS}
    window_area = (TEXT_VOTE_U[1] - TEXT_VOTE_U[0]) * (TEXT_VOTE_V[1] - TEXT_VOTE_V[0])
    for sector in SECTORS:
        points = np.asarray(central_points[sector], dtype=np.float32)
        if len(points) >= 3:
            hull_area = float(cv2.contourArea(cv2.convexHull(points)))
            structure_scores[sector] = min(1.0, hull_area / max(window_area, 1e-6))
        vote_scores[sector] += structure_weight * structure_scores[sector]
    if not candidates:
        return None, counts, scores, central_counts, structure_scores, vote_scores, 0, 0.0, False
    ranked_scores = sorted((vote_scores[sector], sector) for sector in SECTORS)
    winner = ranked_scores[-1][1]
    runner = ranked_scores[-2][1]
    count_gap = central_counts[winner] - central_counts[runner]
    score_gap = ranked_scores[-1][0] - ranked_scores[-2][0]
    ambiguous = (
        central_counts[winner] > 0
        and central_counts[runner] > 0
        and score_gap < min_vote_score_gap
    )
    return (winner if central_counts[winner] > 0 and not ambiguous else None), counts, scores, central_counts, structure_scores, vote_scores, count_gap, score_gap, ambiguous


def _draw(image: np.ndarray, cx: float, cy: float, radius: float, support: float,
          winner: int | None, candidates: list[dict[str, object]], counts: dict[str, int],
          central_counts: dict[str, int], scores: dict[str, float], structure_scores: dict[str, float],
          structure_weight: float, crop_ratio: float) -> np.ndarray:
    out = image.copy()
    cv2.circle(out, (round(cx), round(cy)), round(radius), (0, 255, 255), 10, cv2.LINE_AA)
    cv2.drawMarker(out, (round(cx), round(cy)), (255, 0, 255), cv2.MARKER_CROSS, 80, 8)
    candidate_colors = {1: (0, 165, 255), 2: (255, 180, 0), 3: (180, 80, 255)}
    top_score = max(scores.values(), default=0.0)
    for item in candidates:
        sector = int(item["sector"])
        x, y = item["center"]
        central = TEXT_VOTE_U[0] <= float(item["box_u"]) <= TEXT_VOTE_U[1] and TEXT_VOTE_V[0] <= float(item["box_v"]) <= TEXT_VOTE_V[1]
        color = candidate_colors[sector]
        cv2.circle(out, (round(x), round(y)), 12 if central else 5, color, -1, cv2.LINE_AA)
        if central:
            cv2.circle(out, (round(x), round(y)), 21, (255, 255, 255), 3, cv2.LINE_AA)
    for sector, angle in SECTOR_CENTERS.items():
        polygon = np.round(_window_polygon(cx, cy, radius, angle)).astype(np.int32)
        cv2.polylines(out, [polygon.reshape(-1, 1, 2)], True,
                      (0, 0, 255) if winner == sector else (0, 255, 0), 8, cv2.LINE_AA)
    from PIL import Image, ImageDraw, ImageFont
    pil = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
    painter = ImageDraw.Draw(pil)
    font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 42)
    lines = [
        f"中心裁图×{crop_ratio:.2f}R    圆支持率：{support:.3f}    最终区域：{SECTOR_OUTPUT_CODES.get(winner, '未命中')}    输出角度：{SECTOR_OUTPUT_ANGLES.get(winner, '无')}°",
        f"综合投票值＝中部置信度和＋{structure_weight:g}×结构覆盖率；结构覆盖率为中部候选凸包面积／文字窗口面积",
    ]
    for region in SECTORS:
        sector = next(physical for physical in SECTORS if SECTOR_OUTPUT_CODES[physical] == region)
        score = float(scores.get(str(sector), 0.0))
        structure = float(structure_scores.get(str(sector), 0.0))
        gap = top_score - score
        region = SECTOR_OUTPUT_CODES[sector]
        lines.append(f"区域{region}（{SECTOR_CENTERS[sector]}°）：候选 {central_counts.get(str(sector), 0)}/{counts.get(str(sector), 0)}    投票值 {score:.3f}    结构 {structure:.3f}    距最高差 {gap:.3f}")
    for index, text in enumerate(lines):
        painter.text((35, 145 + index * 58), text, font=font, fill=(255, 220, 0), stroke_width=3, stroke_fill=(0, 0, 0))
    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


def process_one(model, image_path, output, args):
    started = perf_counter()
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(image_path)
    decoded = perf_counter()
    cx, cy, radius, support = fit_inner_circle(image)
    circle_fitted = perf_counter()
    circle_ratio = radius / max(1, image.shape[1])
    crop_ratio = float(getattr(args, "algorithm2_crop_radius_ratio", DEFAULT_CENTER_CROP_RATIO))
    confidence = float(getattr(args, "algorithm2_confidence", 0.25))
    max_candidates = int(getattr(args, "algorithm2_max_candidates_per_box", 128))
    min_central_count_gap = int(getattr(args, "algorithm2_min_central_count_gap", 2))
    min_vote_score_gap = float(getattr(args, "algorithm2_min_vote_score_gap", 0.5))
    structure_weight = float(getattr(args, "algorithm2_structure_weight", 8.0))
    candidates: list[dict[str, object]] = []
    inference_ms = 0.0
    crop_ms = 0.0
    warp_ms = 0.0
    mapping_ms = 0.0
    model_ms = {"preprocess": 0.0, "forward": 0.0, "postprocess": 0.0}
    boxes_ms = []
    min_circle_ratio = float(getattr(args, "algorithm2_circle_radius_ratio_min", 0.089))
    max_circle_ratio = float(getattr(args, "algorithm2_circle_radius_ratio_max", 0.095))
    if radius <= 0 or support < 0.80:
        final = {
            "class_name": "NONE", "result": "NG", "angle": "", "plc_angle": "",
            "reason": f"算法2内圆定位异常，支持率={support:.3f}", "circle_valid": False,
            "algorithm": "algorithm2_fixed_three_boxes", "candidate_count_by_sector": {str(s): 0 for s in SECTORS},
            "model_skipped": True,
        }
        counts = {str(s): 0 for s in SECTORS}
        central_counts = {str(s): 0 for s in SECTORS}
        scores = {str(s): 0.0 for s in SECTORS}
        structure_int = {sector: 0.0 for sector in SECTORS}
        vote_scores_int = {sector: 0.0 for sector in SECTORS}
    elif not min_circle_ratio <= circle_ratio <= max_circle_ratio:
        final = {
            "class_name": "MIXED", "result": "NG", "angle": "", "plc_angle": "",
            "reason": f"混料（内圆半径比例{circle_ratio:.4f}不在Top2允许范围{min_circle_ratio:.4f}~{max_circle_ratio:.4f}）",
            "circle_valid": True, "algorithm": "algorithm2_fixed_three_boxes",
            "candidate_count_by_sector": {str(s): 0 for s in SECTORS}, "model_skipped": True,
        }
        counts = {str(s): 0 for s in SECTORS}
        central_counts = {str(s): 0 for s in SECTORS}
        scores = {str(s): 0.0 for s in SECTORS}
        structure_int = {sector: 0.0 for sector in SECTORS}
        vote_scores_int = {sector: 0.0 for sector in SECTORS}
    else:
        crop_started = perf_counter()
        center_crop, crop_offset = _crop(image, cx, cy, radius, crop_ratio)
        crop_cx, crop_cy = cx - crop_offset[0], cy - crop_offset[1]
        crop_ms = (perf_counter() - crop_started) * 1000
        for sector, center_angle in SECTOR_CENTERS.items():
            warp_started = perf_counter()
            roi, inverse_matrix, _ = _warp_window(center_crop, crop_cx, crop_cy, radius, center_angle)
            infer_started = perf_counter()
            warp_ms += (infer_started - warp_started) * 1000
            result = model.predict(source=roi, imgsz=args.imgsz, conf=confidence,
                                   device=args.device, verbose=False, class_filter={4},
                                   include_masks=False, max_candidates=max_candidates)[0]
            mapped_started = perf_counter()
            predict_ms = (mapped_started - infer_started) * 1000
            inference_ms += predict_ms
            for key in model_ms:
                model_ms[key] += result.timings_ms[key]
            candidates.extend(_candidates(result, crop_offset, cx, cy, radius,
                                           inverse_matrix=inverse_matrix, source_sector=sector))
            mapping_ms += (perf_counter() - mapped_started) * 1000
            boxes_ms.append({"region": SECTOR_OUTPUT_CODES[sector], "angle": center_angle,
                             **{key: round(value, 1) for key, value in result.timings_ms.items()},
                             "predict": round(predict_ms, 1), "candidate_count": len(result.items)})
        winner, counts_int, score_int, central_counts_int, structure_int, vote_scores_int, vote_count_gap, vote_score_gap, vote_ambiguous = _vote(
            candidates, min_central_count_gap, min_vote_score_gap, structure_weight
        )
        counts = {str(sector): count for sector, count in counts_int.items()}
        scores = {str(sector): round(value, 6) for sector, value in score_int.items()}
        central_counts = {str(sector): count for sector, count in central_counts_int.items()}
        structure_scores = {str(sector): round(value, 6) for sector, value in structure_int.items()}
        vote_scores = {str(sector): round(value, 6) for sector, value in vote_scores_int.items()}
        if winner is None:
            angle = ""
            reason = (
                f"三个扇区投票接近，方向不确定（中部票差={vote_count_gap}，投票值差={vote_score_gap:.3f}）"
                if vote_ambiguous else "三个固定绿色框均未检出Top2文字"
            )
            sector_name = "未命中扇区"
            result_status = "NG"
        else:
            angle = SECTOR_CENTERS[winner]
            region = SECTOR_OUTPUT_CODES[winner]
            sector_name = f"区域{region}（中心{angle}°）"
            reason = f"固定三框命中{sector_name}，按置信度与结构覆盖综合评分输出{angle}°"
            result_status = "OK"
        logical_counts = {
            str(region): counts_int[next(physical for physical in SECTORS if SECTOR_OUTPUT_CODES[physical] == region)]
            for region in SECTORS
        }
        logical_scores = {
            str(region): round(score_int[next(physical for physical in SECTORS if SECTOR_OUTPUT_CODES[physical] == region)], 6)
            for region in SECTORS
        }
        logical_central_counts = {
            str(region): central_counts_int[next(physical for physical in SECTORS if SECTOR_OUTPUT_CODES[physical] == region)]
            for region in SECTORS
        }
        logical_structure_scores = {
            str(region): round(structure_int[next(physical for physical in SECTORS if SECTOR_OUTPUT_CODES[physical] == region)], 6)
            for region in SECTORS
        }
        logical_vote_scores = {
            str(region): round(vote_scores_int[next(physical for physical in SECTORS if SECTOR_OUTPUT_CODES[physical] == region)], 6)
            for region in SECTORS
        }
        logical_sector = SECTOR_OUTPUT_CODES[winner] if winner is not None else None
        final = {
            "class_name": "top2" if winner is not None else "NONE",
            "result": result_status,
            "angle": angle,
            "plc_angle": SECTOR_OUTPUT_CODES[winner] if winner is not None else "",
            "reason": reason,
            "circle_valid": True,
            "algorithm": "algorithm2_fixed_three_boxes",
            "final_sector": logical_sector,
            "physical_sector": winner,
            "final_sector_name": sector_name,
            "final_sector_center_angle": angle,
            "candidate_count_by_sector": logical_counts,
            "candidate_central_count_by_sector": logical_central_counts,
            "candidate_confidence_sum_by_sector": logical_scores,
            "candidate_structure_score_by_sector": logical_structure_scores,
            "candidate_vote_score_by_sector": logical_vote_scores,
            "candidate_count": len(candidates),
            "center_crop_ratio": crop_ratio,
            "green_box_u": list(GREEN_BOX_U),
            "green_box_v": list(GREEN_BOX_V),
            "inference_confidence": confidence,
            "max_candidates_per_box": max_candidates,
            "text_vote_u": list(TEXT_VOTE_U),
            "text_vote_v": list(TEXT_VOTE_V),
            "vote_count_gap": vote_count_gap,
            "vote_score_gap": round(vote_score_gap, 6),
            "vote_ambiguous": vote_ambiguous,
            "min_central_count_gap": min_central_count_gap,
            "min_vote_score_gap": min_vote_score_gap,
            "structure_weight": structure_weight,
        }
        final["candidate_points"] = [
            {
                "sector": SECTOR_OUTPUT_CODES[int(item["sector"])],
                "physical_sector": int(item["sector"]),
                "center": [round(float(item["center"][0]), 2), round(float(item["center"][1]), 2)],
                "confidence": round(float(item["confidence"]), 6),
                "box_u": round(float(item["box_u"]), 4),
                "box_v": round(float(item["box_v"]), 4),
                "central_vote": TEXT_VOTE_U[0] <= float(item["box_u"]) <= TEXT_VOTE_U[1] and TEXT_VOTE_V[0] <= float(item["box_v"]) <= TEXT_VOTE_V[1],
            }
            for item in candidates
        ]
    decided = perf_counter()
    final.update({
        "circle_support": support,
        "circle_radius_ratio": circle_ratio,
        "circle_radius_ratio_min": min_circle_ratio,
        "circle_radius_ratio_max": max_circle_ratio,
        "image": Path(image_path).name,
        "source": str(image_path),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "circle": {"cx": cx, "cy": cy, "radius": radius},
        "instance_count": len(candidates),
        "timing_schema": "algorithm2_exclusive_v2",
        "box_timings_ms": boxes_ms,
        "timings_ms": {
            "image_decode": round((decoded - started) * 1000, 1),
            "circle_fit": round((circle_fitted - decoded) * 1000, 1),
            "center_crop": round(crop_ms, 1),
            "roi_warp": round(warp_ms, 1),
            "onnx_preprocess": round(model_ms["preprocess"], 1),
            "onnx_forward": round(model_ms["forward"], 1),
            "onnx_postprocess": round(model_ms["postprocess"], 1),
            "onnx_predict": round(inference_ms, 1),
            "candidate_map": round(mapping_ms, 1),
            # onnx_predict为兼容旧记录的三框预测小计，不再重复计入判定。
            "decision": round((decided - circle_fitted) * 1000 - crop_ms - warp_ms - inference_ms - mapping_ms, 1),
        },
    })
    output.parent.mkdir(parents=True, exist_ok=True)
    model_ran = not bool(final.get("model_skipped"))
    rendered = _draw(image, cx, cy, radius, support, final.get("physical_sector"), candidates,
                     {str(sector): count for sector, count in (counts_int.items() if model_ran else {sector: 0 for sector in SECTORS}.items())},
                     {str(sector): count for sector, count in (central_counts_int.items() if model_ran else {sector: 0 for sector in SECTORS}.items())},
                     {str(sector): round(value, 6) for sector, value in (vote_scores_int.items() if model_ran else {sector: 0.0 for sector in SECTORS}.items())},
                     {str(sector): round(value, 6) for sector, value in (structure_int.items() if model_ran else {sector: 0.0 for sector in SECTORS}.items())},
                     structure_weight, crop_ratio)
    if not cv2.imwrite(str(output), rendered, [cv2.IMWRITE_JPEG_QUALITY, 92]):
        raise OSError(f"结果图保存失败：{output}")
    final["timings_ms"]["overlay_save"] = round((perf_counter() - decided) * 1000, 1)
    final["timings_ms"]["total"] = round((perf_counter() - started) * 1000, 1)
    return final

