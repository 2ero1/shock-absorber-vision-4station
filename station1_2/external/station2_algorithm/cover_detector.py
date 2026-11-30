#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一盖板角度检测程序

- config1：圆/椭圆锚点 EdgeDrawing 环带扫描算法；由 config1 手动指定目标角度，不再使用基准图。
- config2：浅矩形孔完整 360° 环形 ROI 算法。
- 默认从本程序所在目录读取 config1.json 和 config2.json。
- 可通过 ACTIVE_ALGORITHM 或命令行 --algorithm 切换盖板检测算法。

统一角度坐标：
- 竖直向上为 0°。
- 图像坐标系中顺时针为正。
- 向右为 90°，向下为 180°，向左为 270°。
"""
from __future__ import annotations


# ===== config1 pipeline =====
"""
Top1 盖板椭圆孔角度检测 - 几何环带扫描版 v3

核心目标：
1. 检测 Top1 外圈一个等效圆坑/小圆锚点。
2. 不用 HoughCircles。
3. 不用 blob 作为最终圆心来源。
4. 不用极坐标展开 / profile correlation。
5. 最终圆心只来自 EdgeDrawing 的边缘段 / 椭圆 / 轮廓拟合。

核心变化：
- 不再用 response peak 决定 patch 中心。
- patch 中心由“主圆圆心 + 圆坑中心轨道半径 + 扫描角度”决定。
- 这样可以避免圆坑局部高光、暗边、内部纹理把 patch 中心拉偏。

角度坐标：
- 0° 指向图像上方
- 90° 指向图像右方
- 180° 指向图像下方
- 270° 指向图像左方
- 图像坐标系下顺时针为正
"""
import argparse
import copy
import csv
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import cv2
import numpy as np

BUILD_VERSION = '2026-08-26-top2-outer-ring-only-v1'
top1_ANGLE_CONVENTION = '0deg=up, 90deg=right, clockwise in image coordinate'
top1_DEFAULT_CONFIG: Dict[str, Any] = {'common': {'cover_type': 'top1', 'debug': True, 'save_json': True, 'save_csv': True, 'center_method': 'inner_dark_ellipse', 'center_min_radius_px': 100, 'center_max_radius_px': 500, 'center_max_offset_ratio': 0.25, 'min_center_score': 0.15, 'center_search_roi_ratio': 0.55, 'center_dark_threshold_mode': 'otsu', 'center_dark_percentile': 22.0, 'center_dark_threshold_value': 80, 'center_dark_morph_kernel': 11, 'center_fit_min_area_px': 8000, 'center_fit_max_area_px': 300000, 'center_fit_max_axis_ratio': 1.6, 'center_refine_fallback_dark_blob': True, 'blur_kernel': 5}, 'roi': {'outer_radius_px': None, 'r_feature_inner_ratio': 0.55, 'r_feature_outer_ratio': 0.92, 'r_feature_inner_px': None, 'r_feature_outer_px': None}, 'edge': {'period_deg': 60.0, 'angle_min_deg': 330.0, 'angle_max_deg': 55.0, 'min_angle_boundary_margin_deg': 5.0, 'patch_method': 'ring_angle_scan', 'scan_angle_start_deg': 342.0, 'scan_angle_end_deg': 48.0, 'scan_angle_step_deg': 30.0, 'scan_center_radius_px': 0.0, 'scan_center_radius_auto': True, 'scan_max_patches': 60, 'patch_half_size_px': 95, 'patch_local_mask_radius_px': 90, 'draw_scan_patch_boxes': True, 'draw_scan_patch_circles': True, 'draw_scan_patch_centers': True, 'draw_scan_patch_labels': True, 'input_source': 'processed_gray', 'input_filter': 'none', 'gaussian_kernel': 5, 'median_kernel': 5, 'bilateral_d': 9, 'bilateral_sigma_color': 35.0, 'bilateral_sigma_space': 35.0, 'fill_outside_mask_with_median': True, 'anchor_size_class': 'large', 'small_radius_min_px': 26.0, 'small_radius_max_px': 58.0, 'small_expected_radius_px': 40.0, 'large_radius_min_px': 48.0, 'large_radius_max_px': 92.0, 'large_expected_radius_px': 68.0, 'radius_min_px': 48.0, 'radius_max_px': 92.0, 'expected_radius_px': 68.0, 'candidate_center_radius_filter': True, 'candidate_center_radius_auto': True, 'candidate_center_radius_px': 0.0, 'candidate_center_radius_tolerance_px': 30.0, 'max_candidate_center_offset_from_patch_center_px': 45.0, 'min_segment_points': 12, 'use_segment_contours': True, 'segment_dilate_kernel': 1, 'min_contour_points': 30, 'min_arc_coverage': 0.1, 'max_fit_rms_px': 10.0, 'max_axis_ratio': 2.2, 'min_circle_support_points': 12, 'support_tolerance_px': 4.0, 'candidate_shape_mode': 'ellipse_preferred', 'ellipse_source_bonus': 0.12, 'circle_source_penalty': 0.06, 'axis_ratio_expected': 1.35, 'axis_ratio_tolerance': 0.9, 'preferred_patch_index': None, 'preferred_patch_weight': 0.0, 'preferred_anchor_angle_deg': None, 'preferred_anchor_angle_tolerance_deg': 20.0, 'preferred_anchor_angle_weight': 0.0, 'min_patch_margin_px': 0.0, 'min_roi_boundary_margin_px': 0.0, 'candidate_nms_center_dist_px': 20.0, 'candidate_nms_radius_diff_px': 12.0, 'draw_all_candidates': True, 'max_draw_candidates': 80}, 'output': {'debug_dir': 'debug_edge_ring_scan_v3_ellipse', 'result_dir': 'results_edge_ring_scan_v3_ellipse'}}

@dataclass
class top1_CenterResult:
    ok: bool
    cx: float = 0.0
    cy: float = 0.0
    radius: float = 0.0
    score: float = 0.0
    method: str = ''
    fail_reason: str = ''
    contour: Optional[np.ndarray] = None
    prior_cx: Optional[float] = None
    prior_cy: Optional[float] = None
    prior_radius: Optional[float] = None
    radial_coverage: float = 0.0
    radial_fit_rms: Optional[float] = None
    radial_support_points: int = 0
    radial_offset_from_prior: Optional[float] = None
    radial_points: Optional[np.ndarray] = None
    radial_inlier_points: Optional[np.ndarray] = None
    radial_rejected_points: Optional[np.ndarray] = None

@dataclass
class top1_PatchInfo:
    x0: int
    y0: int
    x1: int
    y1: int
    cx: float
    cy: float
    angle_deg: float
    center_radius_px: float

@dataclass
class top1_EdgeCandidate:
    x: float
    y: float
    radius: float
    angle_deg: float
    score: float
    source: str
    patch_index: int
    patch_angle_deg: float
    fit_rms_px: float
    arc_coverage: float
    support_points: int
    axis_ratio: float
    center_radius_px: float
    center_offset_from_patch_px: float
    major_axis_px: float = 0.0
    minor_axis_px: float = 0.0
    ellipse_angle_deg: float = 0.0
    is_ellipse: bool = False
    reject_reason: str = ''
    inner_mean_gray: Optional[float] = None
    outer_ring_mean_gray: Optional[float] = None
    bright_inner_contrast: Optional[float] = None

@dataclass
class top1_AnalysisResult:
    ok: bool
    image_path: str
    fail_reason: str = ''
    image: Optional[np.ndarray] = None
    gray: Optional[np.ndarray] = None
    processed_gray: Optional[np.ndarray] = None
    center_result: Optional[top1_CenterResult] = None
    center: Optional[Tuple[float, float]] = None
    r_inner: float = 0.0
    r_outer: float = 0.0
    annulus_mask: Optional[np.ndarray] = None
    angle_window_mask: Optional[np.ndarray] = None
    patches: Optional[List[top1_PatchInfo]] = None
    segments_count: int = 0
    candidates_raw_count: int = 0
    candidates: Optional[List[top1_EdgeCandidate]] = None
    best_candidate: Optional[top1_EdgeCandidate] = None
    reject_stats: Optional[Dict[str, int]] = None
    debug_paths: Optional[Dict[str, str]] = None
    # Operator-facing progress marker.  This is diagnostic metadata only and
    # never participates in candidate scoring or angle calculation.
    diagnostic_stage: str = '未开始'
    recovery_applied: str = ''

def top1_deep_update(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = top1_deep_update(out[k], v)
        else:
            out[k] = v
    return out

def top1_load_config(config_path: Optional[str]) -> Dict[str, Any]:
    """读取 config1。

    config1 不再读取或生成基准图。目标角度由 angle.specified_angle_deg
    直接给定，角度定义为竖直向上 0°、顺时针增加。
    """
    cfg = top1_deep_update(top1_DEFAULT_CONFIG, {})
    if not config_path:
        return cfg
    config_file = Path(config_path).resolve()
    with open(config_file, 'r', encoding='utf-8') as f:
        user_cfg = json.load(f)
    cfg = top1_deep_update(cfg, user_cfg)
    for key in ('debug_dir', 'result_dir'):
        if key in cfg.get('output', {}):
            p = Path(str(cfg['output'][key]))
            if not p.is_absolute():
                cfg['output'][key] = str(config_file.parent / p)
    cfg.setdefault('angle', {})
    cfg['angle'].setdefault('specified_angle_deg', 0.0)
    return cfg

def top1__odd(value: int, minimum: int=1) -> int:
    value = max(minimum, int(round(value)))
    return value if value % 2 == 1 else value + 1

def top1_wrap_to_period(angle_deg: float, period_deg: float) -> float:
    period = float(period_deg)
    if period <= 0:
        raise ValueError('period_deg 必须大于 0')
    value = (float(angle_deg) + period / 2.0) % period - period / 2.0
    return 0.0 if abs(value) < 1e-09 else float(value)


def top1_periodic_angle_error(
    measured_angle_deg: float,
    specified_angle_deg: float,
    period_deg: float = 60.0,
) -> float:
    """计算 Top1 的周期角度误差。

    定义：
    - 正上方为 0°；
    - 顺时针为正；
    - error = measured - specified；
    - 按 period_deg 周期折算到距离指定方向最近的等价角度。

    period_deg=60 时返回范围 [-30°, 30°)。
    例如：measured=342°, specified=0° -> -18°。
    """
    raw_delta = float(measured_angle_deg) - float(specified_angle_deg)
    return top1_wrap_to_period(raw_delta, float(period_deg))

def top1_image_angle_deg(x: float, y: float, center: Tuple[float, float]) -> float:
    """竖直向上为 0°，图像坐标系顺时针为正。"""
    return (math.degrees(math.atan2(x - center[0], center[1] - y)) + 360.0) % 360.0

def top1_angle_in_range(angle_deg: float, start_deg: float, end_deg: float, margin_deg: float=0.0) -> bool:
    angle = float(angle_deg) % 360.0
    start_raw = float(start_deg) % 360.0
    end_raw = float(end_deg) % 360.0
    start = (start_raw + float(margin_deg)) % 360.0
    end = (end_raw - float(margin_deg)) % 360.0
    if margin_deg > 0 and (end_raw - start_raw) % 360.0 <= 2.0 * float(margin_deg):
        return False
    if start <= end:
        return start <= angle <= end
    return angle >= start or angle <= end

def top1_edge_drawing_available() -> bool:
    return bool(hasattr(cv2, 'ximgproc') and hasattr(cv2.ximgproc, 'createEdgeDrawing'))

def top1_get_edge_segments(ed: Any) -> List[np.ndarray]:
    if not hasattr(ed, 'getSegments'):
        return []
    try:
        segments = ed.getSegments()
    except Exception:
        return []
    if segments is None:
        return []
    out: List[np.ndarray] = []
    for seg in segments:
        arr = np.asarray(seg, dtype=np.float32).reshape(-1, 2)
        if arr.shape[0] >= 2:
            out.append(arr)
    return out

def top1_get_edge_ellipses(ed: Any) -> List[np.ndarray]:
    ellipses = None
    for name in ('detectEllipses', 'getEllipses'):
        if not hasattr(ed, name):
            continue
        try:
            tmp = getattr(ed, name)()
        except Exception:
            continue
        if tmp is not None:
            ellipses = tmp
            break
    if ellipses is None:
        return []
    arr = np.asarray(ellipses)
    if arr.size == 0:
        return []
    if arr.ndim == 1:
        return [arr.astype(np.float64)]
    return [x.astype(np.float64).ravel() for x in arr.reshape(-1, arr.shape[-1])]

def top1_normalize_ellipse_axes(a: float, b: float, angle_deg: float) -> Tuple[float, float, float]:
    """统一椭圆轴长。返回 major_axis, minor_axis, angle。

    OpenCV fitEllipse 返回的是完整轴长，不是半轴。
    如果第二个轴更长，把角度旋转 90°，保证 major_axis 始终是长轴。
    """
    a = abs(float(a))
    b = abs(float(b))
    angle = float(angle_deg)
    if b > a:
        a, b = (b, a)
        angle += 90.0
    return (float(a), float(b), float(angle % 180.0))

def top1_parse_edge_ellipse(raw: Any) -> Optional[Tuple[float, float, float, float, float, float, float, float]]:
    """解析 OpenCV EdgeDrawing 返回的椭圆候选。

    返回：cx, cy, equivalent_radius, axis_ratio, major_axis, minor_axis, angle_deg, score。
    """
    vals = np.asarray(raw, dtype=np.float64).ravel()
    if vals.size < 4:
        return None
    cx, cy = (float(vals[0]), float(vals[1]))
    a_raw, b_raw = (abs(float(vals[2])), abs(float(vals[3])))
    angle = float(vals[4]) if vals.size >= 5 and np.isfinite(vals[4]) else 0.0
    if not (np.isfinite(cx) and np.isfinite(cy) and np.isfinite(a_raw) and np.isfinite(b_raw)):
        return None
    if a_raw <= 1e-06 or b_raw <= 1e-06:
        return None
    if max(a_raw, b_raw) <= 90.0:
        a_raw *= 2.0
        b_raw *= 2.0
    major, minor, angle = top1_normalize_ellipse_axes(a_raw, b_raw, angle)
    radius = 0.25 * (major + minor)
    axis_ratio = major / max(1e-06, minor)
    score = float(vals[5]) if vals.size >= 6 and np.isfinite(vals[5]) else 0.0
    return (cx, cy, float(radius), float(axis_ratio), float(major), float(minor), float(angle), score)

def top1_preprocess_image(image: np.ndarray, cfg: Dict[str, Any]) -> Tuple[np.ndarray, np.ndarray]:
    """只做灰度 + 高斯模糊，不使用 CLAHE。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    blur_kernel = int(cfg['common'].get('blur_kernel', 5))
    if blur_kernel > 1:
        k = top1__odd(blur_kernel, 3)
        processed = cv2.GaussianBlur(gray, (k, k), 0)
    else:
        processed = gray.copy()
    return (gray, processed)

def top1__center_score(x: float, y: float, radius: float, area: float, perimeter: float, shape: Tuple[int, int], max_offset_ratio: float) -> float:
    h, w = shape[:2]
    image_center = np.array([w / 2.0, h / 2.0])
    max_offset = max(1.0, max_offset_ratio * max(w, h))
    center_dist = float(np.linalg.norm(np.array([x, y]) - image_center))
    center_score = max(0.0, 1.0 - center_dist / max_offset)
    circularity = 0.0 if perimeter <= 0 else 4.0 * math.pi * abs(area) / (perimeter * perimeter)
    fill = 0.0 if radius <= 0 else abs(area) / max(1.0, math.pi * radius * radius)
    return 0.55 * center_score + 0.3 * min(1.0, circularity) + 0.15 * min(1.0, fill)

def top1_detect_center_inner_dark_ellipse(gray: np.ndarray, cfg: Dict[str, Any]) -> top1_CenterResult:
    """用中心黑孔暗区轮廓做椭圆拟合，返回椭圆中心作为主圆心。

    这一步解决原 dark_blob/minEnclosingCircle 受孔内高光影响偏心的问题：
    1. 只在图像中心附近搜索，避免夹具/背景黑块干扰；
    2. 对黑孔做阈值分割；
    3. 对暗区外轮廓 fitEllipse；
    4. 使用 ellipse center 作为最终主中心。

    注意：这里仍然只是定位主圆中心，不参与外圈圆孔检测。
    """
    common = cfg['common']
    min_radius = float(common.get('center_min_radius_px', 100))
    max_radius = float(common.get('center_max_radius_px', 500))
    max_offset_ratio = float(common.get('center_max_offset_ratio', 0.25))
    min_score = float(common.get('min_center_score', 0.15))
    h, w = gray.shape[:2]
    image_center = np.array([w / 2.0, h / 2.0], dtype=np.float32)
    roi_ratio = float(common.get('center_search_roi_ratio', 0.55))
    roi_ratio = max(0.1, min(1.0, roi_ratio))
    half_size = int(0.5 * roi_ratio * min(w, h))
    half_size = max(half_size, int(max_radius * 1.2))
    half_size = min(half_size, int(0.5 * min(w, h)))
    x0 = max(0, int(image_center[0] - half_size))
    x1 = min(w, int(image_center[0] + half_size))
    y0 = max(0, int(image_center[1] - half_size))
    y1 = min(h, int(image_center[1] + half_size))
    crop = gray[y0:y1, x0:x1]
    if crop.size == 0:
        return top1_CenterResult(False, fail_reason='CENTER_CROP_EMPTY')
    blur = cv2.GaussianBlur(crop, (5, 5), 0)
    mode = str(common.get('center_dark_threshold_mode', 'otsu')).lower()
    if mode == 'fixed':
        threshold = float(common.get('center_dark_threshold_value', 80))
        mask = (blur <= threshold).astype(np.uint8) * 255
    elif mode == 'percentile':
        percentile = float(common.get('center_dark_percentile', 22.0))
        percentile = max(1.0, min(50.0, percentile))
        threshold = float(np.percentile(blur, percentile))
        mask = (blur <= threshold).astype(np.uint8) * 255
    else:
        _, mask = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    k = top1__odd(int(common.get('center_dark_morph_kernel', 11)), 3)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    max_offset = max_offset_ratio * max(w, h)
    min_area = float(common.get('center_fit_min_area_px', 8000))
    max_area = float(common.get('center_fit_max_area_px', 300000))
    max_axis_ratio = float(common.get('center_fit_max_axis_ratio', 1.6))
    candidates: List[top1_CenterResult] = []
    for contour in contours:
        if len(contour) < 20:
            continue
        area = float(cv2.contourArea(contour))
        if area < min_area or area > max_area:
            continue
        if len(contour) < 5:
            continue
        try:
            (lx, ly), (a_raw, b_raw), e_angle = cv2.fitEllipse(contour)
        except cv2.error:
            continue
        major, minor, _ = top1_normalize_ellipse_axes(float(a_raw), float(b_raw), float(e_angle))
        if major <= 1e-06 or minor <= 1e-06:
            continue
        axis_ratio = major / max(1e-06, minor)
        if axis_ratio > max_axis_ratio:
            continue
        radius = 0.25 * (major + minor)
        if radius < min_radius or radius > max_radius:
            continue
        x = float(lx + x0)
        y = float(ly + y0)
        dist = float(np.linalg.norm(np.array([x, y], dtype=np.float32) - image_center))
        if dist > max_offset:
            continue
        perimeter = float(cv2.arcLength(contour, True))
        center_score = max(0.0, 1.0 - dist / max(1.0, max_offset))
        axis_score = max(0.0, 1.0 - (axis_ratio - 1.0) / max(1e-06, max_axis_ratio - 1.0))
        ellipse_area = math.pi * (major * 0.5) * (minor * 0.5)
        fill_score = max(0.0, min(1.0, area / max(1.0, ellipse_area)))
        score = 0.55 * center_score + 0.3 * axis_score + 0.15 * fill_score
        shifted = contour.copy()
        shifted[:, 0, 0] += x0
        shifted[:, 0, 1] += y0
        if score >= min_score:
            candidates.append(top1_CenterResult(True, x, y, float(radius), float(score), 'inner_dark_ellipse', contour=shifted))
    if not candidates:
        return top1_CenterResult(False, fail_reason='CENTER_INNER_DARK_ELLIPSE_NOT_FOUND')
    return max(candidates, key=lambda item: item.score)

def top1_detect_center_dark_blob(gray: np.ndarray, cfg: Dict[str, Any]) -> top1_CenterResult:
    """用中心暗区域轮廓估计主圆中心。"""
    common = cfg['common']
    min_radius = float(common.get('center_min_radius_px', 100))
    max_radius = float(common.get('center_max_radius_px', 500))
    max_offset_ratio = float(common.get('center_max_offset_ratio', 0.25))
    h, w = gray.shape[:2]
    image_center = np.array([w / 2.0, h / 2.0])
    half_size = int(min(max(w, h), max(max_radius * 2.2, min(w, h) * 0.3)))
    x0 = max(0, int(image_center[0] - half_size))
    x1 = min(w, int(image_center[0] + half_size))
    y0 = max(0, int(image_center[1] - half_size))
    y1 = min(h, int(image_center[1] + half_size))
    crop = gray[y0:y1, x0:x1]
    if crop.size == 0:
        return top1_CenterResult(False, fail_reason='CENTER_CROP_EMPTY')
    median = float(np.median(crop))
    p12 = float(np.percentile(crop, 12))
    threshold = min(p12 + 12.0, median * 0.78)
    mask = (crop <= threshold).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    relaxed_min = max(5.0, min_radius * 0.35)
    max_offset = max_offset_ratio * max(w, h)
    candidates: List[top1_CenterResult] = []
    for contour in contours:
        area = float(cv2.contourArea(contour))
        if area <= 0:
            continue
        (lx, ly), radius = cv2.minEnclosingCircle(contour)
        if radius < relaxed_min or radius > max_radius:
            continue
        x = float(lx + x0)
        y = float(ly + y0)
        if np.linalg.norm(np.array([x, y]) - image_center) > max_offset:
            continue
        perimeter = float(cv2.arcLength(contour, True))
        score = top1__center_score(x, y, radius, area, perimeter, gray.shape, max_offset_ratio)
        shifted = contour.copy()
        shifted[:, 0, 0] += x0
        shifted[:, 0, 1] += y0
        candidates.append(top1_CenterResult(True, x, y, float(radius), score, 'dark_blob', contour=shifted))
    if not candidates:
        return top1_CenterResult(False, fail_reason='CENTER_NOT_FOUND')
    return max(candidates, key=lambda item: item.score)

def top1_detect_center_edge_contour(gray: np.ndarray, cfg: Dict[str, Any]) -> top1_CenterResult:
    """暗区域找不到时，用边缘轮廓兜底找主圆中心；仍然不使用 Hough。"""
    common = cfg['common']
    min_radius = float(common.get('center_min_radius_px', 100))
    max_radius = float(common.get('center_max_radius_px', 500))
    max_offset_ratio = float(common.get('center_max_offset_ratio', 0.25))
    h, w = gray.shape[:2]
    image_center = np.array([w / 2.0, h / 2.0])
    max_offset = max_offset_ratio * max(w, h)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    candidates: List[top1_CenterResult] = []
    for contour in contours:
        if len(contour) < 40:
            continue
        area = float(cv2.contourArea(contour))
        perimeter = float(cv2.arcLength(contour, True))
        if perimeter <= 0:
            continue
        (x, y), radius = cv2.minEnclosingCircle(contour)
        if radius < min_radius or radius > max_radius:
            continue
        if np.linalg.norm(np.array([x, y]) - image_center) > max_offset:
            continue
        score = top1__center_score(x, y, radius, area, perimeter, gray.shape, max_offset_ratio)
        candidates.append(top1_CenterResult(True, float(x), float(y), float(radius), score, 'edge_contour', contour=contour))
    if not candidates:
        return top1_CenterResult(False, fail_reason='CENTER_NOT_FOUND')
    return max(candidates, key=lambda item: item.score)


def top1__fit_circle(points: np.ndarray) -> Tuple[float, float, float, np.ndarray]:
    """最小二乘圆拟合，返回圆心、半径和每个点的有符号径向残差。"""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    if pts.shape[0] < 3:
        raise ValueError('CIRCLE_FIT_NEEDS_AT_LEAST_THREE_POINTS')
    if not np.all(np.isfinite(pts)):
        raise ValueError('CIRCLE_FIT_POINTS_NOT_FINITE')
    matrix = np.column_stack((2.0 * pts[:, 0], 2.0 * pts[:, 1], np.ones(pts.shape[0])))
    rhs = pts[:, 0] ** 2 + pts[:, 1] ** 2
    cx, cy, offset = np.linalg.lstsq(matrix, rhs, rcond=None)[0]
    radius_sq = float(offset + cx * cx + cy * cy)
    if radius_sq <= 0.0 or not np.isfinite(radius_sq):
        raise ValueError('CIRCLE_FIT_RADIUS_INVALID')
    radius = math.sqrt(radius_sq)
    residuals = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) - radius
    return (float(cx), float(cy), float(radius), residuals)


def top1_refine_center_radial_outer_edge(
    gray: np.ndarray,
    prior: top1_CenterResult,
    cfg: Dict[str, Any],
) -> top1_CenterResult:
    """以暗区椭圆的圆心为先验，拟合中心凹槽外侧的暗到亮圆边界。"""
    refine_cfg = cfg.get('center_refine', {})
    radius_min = float(refine_cfg.get('radius_min_px', 210.0))
    radius_max = float(refine_cfg.get('radius_max_px', 235.0))
    ray_count = max(12, int(refine_cfg.get('num_rays', 720)))
    sample_step = max(0.1, float(refine_cfg.get('radial_step_px', 0.5)))
    min_gradient = float(refine_cfg.get('min_gradient', 3.0))
    min_coverage = float(refine_cfg.get('min_coverage', 0.80))
    allow_relaxed_coverage = bool(refine_cfg.get('allow_relaxed_coverage', True))
    relaxed_min_coverage = float(refine_cfg.get('relaxed_min_coverage', min_coverage))
    relaxed_min_support_ratio = float(refine_cfg.get('relaxed_min_support_ratio', 0.65))
    relaxed_min_support = max(3, int(math.ceil(ray_count * relaxed_min_support_ratio)))
    max_fit_rms = float(refine_cfg.get('max_fit_rms_px', 2.5))
    max_center_offset = float(refine_cfg.get('max_center_offset_from_prior_px', 15.0))
    outlier_reject = float(refine_cfg.get('outlier_reject_px', 3.0))
    edge_mode = str(refine_cfg.get('edge_mode', 'dark_to_bright_outer')).lower()

    def coverage_is_sufficient(coverage: float, support_points: int) -> bool:
        if coverage >= min_coverage:
            return True
        return (
            allow_relaxed_coverage
            and coverage >= relaxed_min_coverage
            and support_points >= relaxed_min_support
        )

    base = {
        'prior_cx': float(prior.cx),
        'prior_cy': float(prior.cy),
        'prior_radius': float(prior.radius),
        'contour': prior.contour,
    }

    def failed(
        reason: str,
        *,
        coverage: float = 0.0,
        support_points: int = 0,
        fit_rms: Optional[float] = None,
        offset_from_prior: Optional[float] = None,
        points: Optional[np.ndarray] = None,
        inlier_points: Optional[np.ndarray] = None,
        rejected_points: Optional[np.ndarray] = None,
    ) -> top1_CenterResult:
        return top1_CenterResult(
            False,
            prior.cx,
            prior.cy,
            prior.radius,
            prior.score,
            'radial_outer_edge',
            reason,
            **base,
            radial_coverage=float(coverage),
            radial_fit_rms=fit_rms,
            radial_support_points=int(support_points),
            radial_offset_from_prior=offset_from_prior,
            radial_points=points,
            radial_inlier_points=inlier_points,
            radial_rejected_points=rejected_points,
        )

    if not prior.ok:
        return failed('CENTER_RADIAL_REFINE_PRIOR_NOT_AVAILABLE')
    if edge_mode != 'dark_to_bright_outer':
        return failed('CENTER_RADIAL_REFINE_UNSUPPORTED_EDGE_MODE')
    if radius_min <= 0.0 or radius_max <= radius_min:
        return failed('CENTER_RADIAL_REFINE_RADIUS_RANGE_INVALID')
    if gray.ndim != 2 or gray.size == 0:
        return failed('CENTER_RADIAL_REFINE_GRAY_INVALID')

    radii = np.arange(radius_min, radius_max + 0.5 * sample_step, sample_step, dtype=np.float32)
    if radii.size < 3:
        return failed('CENTER_RADIAL_REFINE_RADIUS_SAMPLES_TOO_FEW')
    angles = np.arange(ray_count, dtype=np.float32) * (2.0 * math.pi / ray_count)
    unit_x = np.sin(angles)
    unit_y = -np.cos(angles)
    map_x = float(prior.cx) + unit_x[:, None] * radii[None, :]
    map_y = float(prior.cy) + unit_y[:, None] * radii[None, :]
    samples = cv2.remap(
        gray,
        map_x.astype(np.float32),
        map_y.astype(np.float32),
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    ).astype(np.float32)
    gradients = np.gradient(samples, float(sample_step), axis=1)
    best_indices = np.argmax(gradients, axis=1)
    strengths = gradients[np.arange(ray_count), best_indices]
    valid = strengths >= min_gradient
    selected_radii = radii[best_indices]
    all_points = np.column_stack((
        float(prior.cx) + unit_x * selected_radii,
        float(prior.cy) + unit_y * selected_radii,
    )).astype(np.float64)
    valid_points = all_points[valid]
    initial_coverage = float(valid_points.shape[0] / ray_count)
    if valid_points.shape[0] < 3 or not coverage_is_sufficient(initial_coverage, int(valid_points.shape[0])):
        return failed(
            'CENTER_RADIAL_REFINE_COVERAGE_TOO_LOW',
            coverage=initial_coverage,
            support_points=int(valid_points.shape[0]),
            points=valid_points,
        )

    try:
        _, _, _, initial_residuals = top1__fit_circle(valid_points)
    except ValueError as exc:
        return failed(str(exc), coverage=initial_coverage, support_points=int(valid_points.shape[0]), points=valid_points)
    inlier_mask = np.abs(initial_residuals) <= outlier_reject
    inlier_points = valid_points[inlier_mask]
    rejected_points = valid_points[~inlier_mask]
    coverage = float(inlier_points.shape[0] / ray_count)
    if inlier_points.shape[0] < 3 or not coverage_is_sufficient(coverage, int(inlier_points.shape[0])):
        return failed(
            'CENTER_RADIAL_REFINE_COVERAGE_TOO_LOW_AFTER_OUTLIER_REJECT',
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )

    try:
        cx, cy, radius, residuals = top1__fit_circle(inlier_points)
    except ValueError as exc:
        return failed(
            str(exc),
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )
    fit_rms = float(math.sqrt(float(np.mean(residuals ** 2))))
    offset_from_prior = float(math.hypot(cx - float(prior.cx), cy - float(prior.cy)))
    if radius < radius_min or radius > radius_max:
        return failed(
            'CENTER_RADIAL_REFINE_RADIUS_OUT_OF_RANGE',
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            fit_rms=fit_rms,
            offset_from_prior=offset_from_prior,
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )
    if fit_rms > max_fit_rms:
        return failed(
            'CENTER_RADIAL_REFINE_FIT_RMS_TOO_LARGE',
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            fit_rms=fit_rms,
            offset_from_prior=offset_from_prior,
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )
    if offset_from_prior > max_center_offset:
        return failed(
            'CENTER_RADIAL_REFINE_OFFSET_FROM_PRIOR_TOO_LARGE',
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            fit_rms=fit_rms,
            offset_from_prior=offset_from_prior,
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )
    return top1_CenterResult(
        True,
        cx,
        cy,
        radius,
        prior.score,
        'inner_dark_ellipse+radial_outer_edge',
        **base,
        radial_coverage=coverage,
        radial_fit_rms=fit_rms,
        radial_support_points=int(inlier_points.shape[0]),
        radial_offset_from_prior=offset_from_prior,
        radial_points=valid_points,
        radial_inlier_points=inlier_points,
        radial_rejected_points=rejected_points,
    )


def top1_refine_center_radial_grid_fallback(
    gray: np.ndarray,
    prior: top1_CenterResult,
    cfg: Dict[str, Any],
) -> top1_CenterResult:
    """当逐射线最强边拟合失败时，用整圆暗到亮对比搜索恢复中心。

    空心工件内部可见背景或高光时，粗椭圆圆心可能偏移，并且单条射线上的
    最强梯度不一定属于目标外边界。本回退先在粗圆心附近联合搜索圆心和半径，
    再在最佳整圆附近做亚像素射线拟合；只有覆盖率、RMS、半径和偏移均合格
    时才接受结果。
    """
    refine_cfg = cfg.get('center_refine', {})
    radius_min = float(refine_cfg.get('grid_fallback_radius_min_px', 205.0))
    radius_max = float(refine_cfg.get('grid_fallback_radius_max_px', 245.0))
    expected_radius = float(refine_cfg.get('grid_fallback_expected_radius_px', 223.0))
    center_max_offset = float(refine_cfg.get('grid_fallback_center_max_offset_px', 45.0))
    center_step = max(0.5, float(refine_cfg.get('grid_fallback_center_step_px', 3.0)))
    radius_step = max(0.5, float(refine_cfg.get('grid_fallback_radius_step_px', 2.0)))
    coarse_ray_count = max(90, int(refine_cfg.get('grid_fallback_coarse_num_rays', 360)))
    contrast_offset = max(0.5, float(refine_cfg.get('grid_fallback_contrast_offset_px', 3.0)))
    expected_radius_penalty = max(
        0.0,
        float(refine_cfg.get('grid_fallback_expected_radius_penalty', 0.0005)),
    )
    local_half_width = max(
        2.0,
        float(refine_cfg.get('grid_fallback_local_half_width_px', 7.0)),
    )
    ray_count = max(180, int(refine_cfg.get('num_rays', 720)))
    sample_step = max(0.1, float(refine_cfg.get('radial_step_px', 0.5)))
    min_gradient = float(refine_cfg.get('min_gradient', 3.0))
    min_coverage = float(refine_cfg.get('grid_fallback_min_coverage', 0.70))
    max_fit_rms = float(refine_cfg.get('grid_fallback_max_fit_rms_px', 2.5))
    outlier_reject = float(refine_cfg.get('outlier_reject_px', 3.0))

    base = {
        'prior_cx': float(prior.cx),
        'prior_cy': float(prior.cy),
        'prior_radius': float(prior.radius),
        'contour': prior.contour,
    }

    def failed(
        reason: str,
        *,
        coverage: float = 0.0,
        support_points: int = 0,
        fit_rms: Optional[float] = None,
        offset_from_prior: Optional[float] = None,
        points: Optional[np.ndarray] = None,
        inlier_points: Optional[np.ndarray] = None,
        rejected_points: Optional[np.ndarray] = None,
    ) -> top1_CenterResult:
        return top1_CenterResult(
            False,
            prior.cx,
            prior.cy,
            prior.radius,
            prior.score,
            'radial_grid_fallback',
            reason,
            **base,
            radial_coverage=float(coverage),
            radial_fit_rms=fit_rms,
            radial_support_points=int(support_points),
            radial_offset_from_prior=offset_from_prior,
            radial_points=points,
            radial_inlier_points=inlier_points,
            radial_rejected_points=rejected_points,
        )

    if not prior.ok:
        return failed('CENTER_RADIAL_GRID_FALLBACK_PRIOR_NOT_AVAILABLE')
    if gray.ndim != 2 or gray.size == 0:
        return failed('CENTER_RADIAL_GRID_FALLBACK_GRAY_INVALID')
    if radius_min <= 0.0 or radius_max <= radius_min:
        return failed('CENTER_RADIAL_GRID_FALLBACK_RADIUS_RANGE_INVALID')
    if center_max_offset <= 0.0:
        return failed('CENTER_RADIAL_GRID_FALLBACK_CENTER_RANGE_INVALID')

    center_offsets = np.arange(
        -center_max_offset,
        center_max_offset + 0.5 * center_step,
        center_step,
        dtype=np.float32,
    )
    candidate_radii = np.arange(
        radius_min,
        radius_max + 0.5 * radius_step,
        radius_step,
        dtype=np.float32,
    )
    hypotheses = [
        (dx, dy, radius)
        for dy in center_offsets
        for dx in center_offsets
        if float(dx * dx + dy * dy) <= center_max_offset * center_max_offset
        for radius in candidate_radii
    ]
    if not hypotheses:
        return failed('CENTER_RADIAL_GRID_FALLBACK_NO_HYPOTHESIS')

    hypothesis_array = np.asarray(hypotheses, dtype=np.float32)
    candidate_cx = float(prior.cx) + hypothesis_array[:, 0]
    candidate_cy = float(prior.cy) + hypothesis_array[:, 1]
    candidate_radius = hypothesis_array[:, 2]
    coarse_angles = (
        np.arange(coarse_ray_count, dtype=np.float32)
        * np.float32(2.0 * math.pi / coarse_ray_count)
    )
    coarse_unit_x = np.sin(coarse_angles)
    coarse_unit_y = -np.cos(coarse_angles)
    radius_inside = candidate_radius[:, None] - contrast_offset
    radius_outside = candidate_radius[:, None] + contrast_offset
    map_inside_x = candidate_cx[:, None] + coarse_unit_x[None, :] * radius_inside
    map_inside_y = candidate_cy[:, None] + coarse_unit_y[None, :] * radius_inside
    map_outside_x = candidate_cx[:, None] + coarse_unit_x[None, :] * radius_outside
    map_outside_y = candidate_cy[:, None] + coarse_unit_y[None, :] * radius_outside
    inside = cv2.remap(
        gray,
        map_inside_x,
        map_inside_y,
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    ).astype(np.float32)
    outside = cv2.remap(
        gray,
        map_outside_x,
        map_outside_y,
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    ).astype(np.float32)
    contrast = outside - inside
    coarse_coverage = np.mean(contrast >= min_gradient, axis=1)
    positive_contrast = np.mean(np.clip(contrast, 0.0, 40.0), axis=1)
    lower_quartile = np.percentile(contrast, 25.0, axis=1)
    score = (
        coarse_coverage
        + 0.01 * positive_contrast
        + 0.002 * lower_quartile
        - expected_radius_penalty * np.abs(candidate_radius - expected_radius)
    )
    best_index = int(np.argmax(score))
    coarse_cx = float(candidate_cx[best_index])
    coarse_cy = float(candidate_cy[best_index])
    coarse_radius = float(candidate_radius[best_index])

    radii = np.arange(
        coarse_radius - local_half_width,
        coarse_radius + local_half_width + 0.5 * sample_step,
        sample_step,
        dtype=np.float32,
    )
    angles = (
        np.arange(ray_count, dtype=np.float32)
        * np.float32(2.0 * math.pi / ray_count)
    )
    unit_x = np.sin(angles)
    unit_y = -np.cos(angles)
    map_x = coarse_cx + unit_x[:, None] * radii[None, :]
    map_y = coarse_cy + unit_y[:, None] * radii[None, :]
    samples = cv2.remap(
        gray,
        map_x,
        map_y,
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    ).astype(np.float32)
    gradients = np.gradient(samples, sample_step, axis=1)
    best_indices = np.argmax(gradients, axis=1)
    strengths = gradients[np.arange(ray_count), best_indices]
    selected_radii = radii[best_indices]
    valid = strengths >= min_gradient
    valid_points = np.column_stack((
        coarse_cx + unit_x[valid] * selected_radii[valid],
        coarse_cy + unit_y[valid] * selected_radii[valid],
    )).astype(np.float64)
    if valid_points.shape[0] < 3:
        return failed(
            'CENTER_RADIAL_GRID_FALLBACK_SUPPORT_TOO_LOW',
            support_points=int(valid_points.shape[0]),
            points=valid_points,
        )

    try:
        _, _, _, initial_residuals = top1__fit_circle(valid_points)
    except ValueError as exc:
        return failed(str(exc), support_points=int(valid_points.shape[0]), points=valid_points)
    inlier_mask = np.abs(initial_residuals) <= outlier_reject
    inlier_points = valid_points[inlier_mask]
    rejected_points = valid_points[~inlier_mask]
    coverage = float(inlier_points.shape[0] / ray_count)
    if inlier_points.shape[0] < 3 or coverage < min_coverage:
        return failed(
            'CENTER_RADIAL_GRID_FALLBACK_COVERAGE_TOO_LOW',
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )

    try:
        cx, cy, radius, residuals = top1__fit_circle(inlier_points)
    except ValueError as exc:
        return failed(
            str(exc),
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )
    fit_rms = float(math.sqrt(float(np.mean(residuals ** 2))))
    offset_from_prior = float(math.hypot(cx - float(prior.cx), cy - float(prior.cy)))
    if radius < radius_min or radius > radius_max:
        return failed(
            'CENTER_RADIAL_GRID_FALLBACK_RADIUS_OUT_OF_RANGE',
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            fit_rms=fit_rms,
            offset_from_prior=offset_from_prior,
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )
    if fit_rms > max_fit_rms:
        return failed(
            'CENTER_RADIAL_GRID_FALLBACK_FIT_RMS_TOO_LARGE',
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            fit_rms=fit_rms,
            offset_from_prior=offset_from_prior,
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )
    if offset_from_prior > center_max_offset:
        return failed(
            'CENTER_RADIAL_GRID_FALLBACK_OFFSET_FROM_PRIOR_TOO_LARGE',
            coverage=coverage,
            support_points=int(inlier_points.shape[0]),
            fit_rms=fit_rms,
            offset_from_prior=offset_from_prior,
            points=valid_points,
            inlier_points=inlier_points,
            rejected_points=rejected_points,
        )
    return top1_CenterResult(
        True,
        cx,
        cy,
        radius,
        prior.score,
        'inner_dark_ellipse+radial_grid_fallback',
        **base,
        radial_coverage=coverage,
        radial_fit_rms=fit_rms,
        radial_support_points=int(inlier_points.shape[0]),
        radial_offset_from_prior=offset_from_prior,
        radial_points=valid_points,
        radial_inlier_points=inlier_points,
        radial_rejected_points=rejected_points,
    )


def top1_detect_main_center(gray: np.ndarray, cfg: Dict[str, Any]) -> top1_CenterResult:
    """主圆心定位入口。

    默认使用 inner_dark_ellipse：把中心黑孔暗区拟合成椭圆，
    用椭圆中心作为主中心；如果失败，再按配置回退到旧 dark_blob / edge_contour。
    """
    common = cfg.get('common', {})
    method = str(common.get('center_method', 'inner_dark_ellipse')).lower()
    if method in ('inner_dark_ellipse', 'dark_ellipse', 'inner_ellipse'):
        prior = top1_detect_center_inner_dark_ellipse(gray, cfg)
        if prior.ok:
            refine_cfg = cfg.get('center_refine', {})
            if not bool(refine_cfg.get('enabled', False)):
                return prior
            radial = top1_refine_center_radial_outer_edge(gray, prior, cfg)
            if radial.ok:
                return radial
            if bool(refine_cfg.get('allow_grid_fallback', False)):
                grid_fallback = top1_refine_center_radial_grid_fallback(gray, prior, cfg)
                if grid_fallback.ok:
                    return grid_fallback
            if bool(refine_cfg.get('allow_fallback_to_prior', False)):
                prior.method = 'inner_dark_ellipse+radial_refine_fallback'
                prior.fail_reason = radial.fail_reason
                prior.prior_cx = float(prior.cx)
                prior.prior_cy = float(prior.cy)
                prior.prior_radius = float(prior.radius)
                prior.radial_coverage = radial.radial_coverage
                prior.radial_fit_rms = radial.radial_fit_rms
                prior.radial_support_points = radial.radial_support_points
                prior.radial_offset_from_prior = radial.radial_offset_from_prior
                prior.radial_points = radial.radial_points
                prior.radial_inlier_points = radial.radial_inlier_points
                prior.radial_rejected_points = radial.radial_rejected_points
                return prior
            return radial
        if not bool(common.get('center_refine_fallback_dark_blob', True)):
            return prior
        dark = top1_detect_center_dark_blob(gray, cfg)
        if dark.ok:
            return dark
        edge = top1_detect_center_edge_contour(gray, cfg)
        if edge.ok:
            return edge
        return top1_CenterResult(False, fail_reason=prior.fail_reason or 'CENTER_NOT_FOUND')
    if method in ('dark_blob', 'blob'):
        dark = top1_detect_center_dark_blob(gray, cfg)
        if dark.ok:
            return dark
        edge = top1_detect_center_edge_contour(gray, cfg)
        if edge.ok:
            return edge
        return top1_CenterResult(False, fail_reason='CENTER_NOT_FOUND')
    if method in ('edge_contour', 'edge'):
        edge = top1_detect_center_edge_contour(gray, cfg)
        if edge.ok:
            return edge
        dark = top1_detect_center_dark_blob(gray, cfg)
        if dark.ok:
            return dark
        return top1_CenterResult(False, fail_reason='CENTER_NOT_FOUND')
    return top1_CenterResult(False, fail_reason=f'UNKNOWN_CENTER_METHOD_{method}')

def top1_resolve_feature_radii(shape: Tuple[int, int], center: Tuple[float, float], cfg: Dict[str, Any]) -> Tuple[float, float, float]:
    roi = cfg['roi']
    h, w = shape[:2]
    max_possible = min(center[0], center[1], w - center[0] - 1, h - center[1] - 1)
    outer_radius = roi.get('outer_radius_px')
    outer_radius = float(outer_radius) if outer_radius is not None else float(max_possible)
    inner_px = roi.get('r_feature_inner_px')
    outer_px = roi.get('r_feature_outer_px')
    r_inner = float(inner_px) if inner_px is not None else outer_radius * float(roi.get('r_feature_inner_ratio', 0.55))
    r_outer = float(outer_px) if outer_px is not None else outer_radius * float(roi.get('r_feature_outer_ratio', 0.92))
    if r_inner <= 0 or r_outer <= r_inner:
        raise ValueError('ANNULUS_INVALID')
    r_outer = min(r_outer, max_possible)
    return (r_inner, r_outer, outer_radius)

def top1_build_annulus_mask(shape: Tuple[int, int], center: Tuple[float, float], r_inner: float, r_outer: float) -> np.ndarray:
    yy, xx = np.indices(shape[:2], dtype=np.float32)
    dist = np.sqrt((xx - float(center[0])) ** 2 + (yy - float(center[1])) ** 2)
    return ((dist >= float(r_inner)) & (dist <= float(r_outer))).astype(np.uint8) * 255

def top1_build_angle_window_mask(shape: Tuple[int, int], center: Tuple[float, float], annulus_mask: np.ndarray, start_deg: float, end_deg: float) -> np.ndarray:
    ys, xs = np.indices(shape[:2])
    angles = (np.degrees(np.arctan2(xs.astype(np.float32) - float(center[0]), float(center[1]) - ys.astype(np.float32))) + 360.0) % 360.0
    start = float(start_deg) % 360.0
    end = float(end_deg) % 360.0
    if start <= end:
        angle_mask = (angles >= start) & (angles <= end)
    else:
        angle_mask = (angles >= start) | (angles <= end)
    return np.where((annulus_mask > 0) & angle_mask, 255, 0).astype(np.uint8)

def top1_resolve_scan_radius(analysis: top1_AnalysisResult, cfg: Dict[str, Any]) -> float:
    edge = cfg['edge']
    explicit = float(edge.get('scan_center_radius_px', 0.0) or 0.0)
    if explicit > 0 and (not bool(edge.get('scan_center_radius_auto', True))):
        return explicit
    return 0.5 * (float(analysis.r_inner) + float(analysis.r_outer))

def top1_fixed_patch_from_center(cx: float, cy: float, half: int, shape: Tuple[int, int]) -> Tuple[int, int, int, int]:
    h, w = shape[:2]
    x0 = max(0, int(round(cx)) - half)
    y0 = max(0, int(round(cy)) - half)
    x1 = min(w, int(round(cx)) + half + 1)
    y1 = min(h, int(round(cy)) + half + 1)
    return (x0, y0, x1, y1)

def top1__angle_sequence(start: float, end: float, step: float) -> np.ndarray:
    """按固定步长生成角度序列，并正确处理跨越 360° 的区间。

    例如 start=342、end=48、step=15 时输出：
    342、357、12、27、42，而不会错误插入与 357°只差 3°的 0°。
    """
    start = float(start) % 360.0
    end = float(end) % 360.0
    step = max(0.5, float(step))
    span = (end - start) % 360.0
    step_count = int(math.floor(span / step + 1e-9))
    return (
        start + np.arange(step_count + 1, dtype=np.float64) * step
    ) % 360.0

def top1_resolve_scan_angle_range(edge: Dict[str, Any]) -> Tuple[float, float]:
    """解析 patch 扫描角度范围。

    这里故意把“大 ROI 角度”和“patch 遍历角度”分开：
    - angle_min_deg / angle_max_deg：用于生成大扇形 ROI mask，也用于最终候选合法性判断；
    - scan_angle_start_deg / scan_angle_end_deg：只控制橙色 patch 从哪个角度开始、到哪个角度结束。

    如果 scan_angle_start_deg / scan_angle_end_deg 没填，则自动使用 ROI 角度范围，
    并扣除 min_angle_boundary_margin_deg，避免 patch 从边界开始扫。
    """
    roi_start = float(edge.get('angle_min_deg', 330.0))
    roi_end = float(edge.get('angle_max_deg', 55.0))
    margin = float(edge.get('min_angle_boundary_margin_deg', 0.0))
    scan_start_raw = edge.get('scan_angle_start_deg', None)
    scan_end_raw = edge.get('scan_angle_end_deg', None)
    if scan_start_raw is None:
        scan_start = roi_start + margin
    else:
        scan_start = float(scan_start_raw)
    if scan_end_raw is None:
        scan_end = roi_end - margin
    else:
        scan_end = float(scan_end_raw)
    return (scan_start % 360.0, scan_end % 360.0)

def top1_generate_ring_scan_patches(analysis: top1_AnalysisResult, cfg: Dict[str, Any]) -> List[top1_PatchInfo]:
    """按固定半径圆轨道和独立扫描角度生成 patch。

    这一步不再看 response 亮点，因此不会被圆坑局部高光拉偏。
    patch 中心 = 主圆中心 + 扫描半径 * 当前扫描角度方向。

    注意：
    - 大扇形 ROI 仍由 angle_min_deg / angle_max_deg 控制；
    - patch 起始/结束角度由 scan_angle_start_deg / scan_angle_end_deg 控制；
    - 两者分开后，调 patch 起始角不会切掉整体 ROI 里的特征。
    """
    if analysis.center is None or analysis.annulus_mask is None:
        return []
    edge = cfg['edge']
    cx0, cy0 = analysis.center
    scan_r = top1_resolve_scan_radius(analysis, cfg)
    scan_start, scan_end = top1_resolve_scan_angle_range(edge)
    step = max(0.5, float(edge.get('scan_angle_step_deg', 3.0)))
    half = int(edge.get('patch_half_size_px', 70))
    max_patches = int(edge.get('scan_max_patches', 60))
    angles = top1__angle_sequence(scan_start, scan_end, step)
    patches: List[top1_PatchInfo] = []
    h, w = analysis.annulus_mask.shape[:2]
    for angle in angles:
        rad = math.radians(float(angle))
        pcx = float(cx0 + scan_r * math.sin(rad))
        pcy = float(cy0 - scan_r * math.cos(rad))
        ix = int(round(pcx))
        iy = int(round(pcy))
        if ix < 0 or iy < 0 or ix >= w or (iy >= h):
            continue
        if analysis.annulus_mask[iy, ix] == 0:
            continue
        x0, y0, x1, y1 = top1_fixed_patch_from_center(pcx, pcy, half, analysis.annulus_mask.shape[:2])
        if x1 <= x0 or y1 <= y0:
            continue
        patches.append(top1_PatchInfo(x0, y0, x1, y1, pcx, pcy, float(angle) % 360.0, scan_r))
        if len(patches) >= max_patches:
            break
    return patches

def top1_prepare_edge_input(base: np.ndarray, patch_mask: np.ndarray, cfg: Dict[str, Any]) -> np.ndarray:
    """准备 EdgeDrawing 输入图。

    patch 外区域填充为局部中位数，避免 mask 边界产生强假边缘。
    """
    edge_cfg = cfg['edge']
    img = base.copy()
    if bool(edge_cfg.get('fill_outside_mask_with_median', True)):
        vals = img[patch_mask > 0]
        fill = int(np.median(vals)) if vals.size else int(np.median(img))
        img[patch_mask == 0] = fill
    else:
        img = cv2.bitwise_and(img, img, mask=patch_mask)
    mode = str(edge_cfg.get('input_filter', 'none')).lower()
    if mode == 'gaussian':
        k = top1__odd(int(edge_cfg.get('gaussian_kernel', 5)), 3)
        img = cv2.GaussianBlur(img, (k, k), 0)
    elif mode == 'median':
        k = top1__odd(int(edge_cfg.get('median_kernel', 5)), 3)
        img = cv2.medianBlur(img, k)
    elif mode == 'bilateral':
        img = cv2.bilateralFilter(img, int(edge_cfg.get('bilateral_d', 9)), float(edge_cfg.get('bilateral_sigma_color', 35.0)), float(edge_cfg.get('bilateral_sigma_space', 35.0)))
    return img

def top1_support_metrics(points: np.ndarray, cx: float, cy: float, radius: float, tolerance: float) -> Tuple[float, float, int]:
    pts = np.asarray(points, dtype=np.float32).reshape(-1, 2)
    if pts.size == 0 or radius <= 0:
        return (999.0, 0.0, 0)
    dx = pts[:, 0] - float(cx)
    dy = pts[:, 1] - float(cy)
    d = np.sqrt(dx * dx + dy * dy)
    errors = np.abs(d - float(radius))
    rms = float(np.sqrt(np.mean(errors * errors))) if errors.size else 999.0
    support = errors <= float(tolerance)
    support_points = int(np.count_nonzero(support))
    if support_points <= 0:
        return (rms, 0.0, 0)
    angles = (np.degrees(np.arctan2(dy[support], dx[support])) + 360.0) % 360.0
    bins = np.floor(angles / 5.0).astype(np.int32)
    coverage = float(len(np.unique(bins)) / 72.0)
    return (rms, coverage, support_points)

def top1_ellipse_support_metrics(points: np.ndarray, cx: float, cy: float, major_axis: float, minor_axis: float, angle_deg: float, tolerance: float) -> Tuple[float, float, int]:
    """按椭圆模型计算边缘点支持度。

    旧版把真实椭圆孔强行当圆计算误差，容易导致 fit_rms 偏大。
    这里把点旋转到椭圆坐标系，用归一化椭圆方程判断点是否贴近椭圆边界。
    """
    pts = np.asarray(points, dtype=np.float32).reshape(-1, 2)
    if pts.size == 0 or major_axis <= 1e-06 or minor_axis <= 1e-06:
        return (999.0, 0.0, 0)
    a = float(major_axis) / 2.0
    b = float(minor_axis) / 2.0
    mean_r = 0.5 * (a + b)
    theta = math.radians(float(angle_deg))
    ct, st = (math.cos(theta), math.sin(theta))
    dx = pts[:, 0] - float(cx)
    dy = pts[:, 1] - float(cy)
    xr = dx * ct + dy * st
    yr = -dx * st + dy * ct
    q = np.sqrt((xr / max(a, 1e-06)) ** 2 + (yr / max(b, 1e-06)) ** 2)
    errors = np.abs(q - 1.0) * mean_r
    rms = float(np.sqrt(np.mean(errors * errors))) if errors.size else 999.0
    support = errors <= float(tolerance)
    support_points = int(np.count_nonzero(support))
    if support_points <= 0:
        return (rms, 0.0, 0)
    angles = (np.degrees(np.arctan2(yr[support] / max(b, 1e-06), xr[support] / max(a, 1e-06))) + 360.0) % 360.0
    bins = np.floor(angles / 5.0).astype(np.int32)
    coverage = float(len(np.unique(bins)) / 72.0)
    return (rms, coverage, support_points)

def top1_is_ellipse_source(source: str) -> bool:
    return 'ellipse' in str(source).lower()

def top1_draw_candidate_shape(canvas: np.ndarray, cand: top1_EdgeCandidate, color: Tuple[int, int, int], thickness: int) -> None:
    """画候选形状：椭圆候选画椭圆，圆候选才画圆。"""
    center = (int(round(cand.x)), int(round(cand.y)))
    if cand.is_ellipse and cand.major_axis_px > 1 and (cand.minor_axis_px > 1):
        axes = (max(1, int(round(cand.major_axis_px / 2.0))), max(1, int(round(cand.minor_axis_px / 2.0))))
        cv2.ellipse(canvas, center, axes, float(cand.ellipse_angle_deg), 0, 360, color, thickness)
    else:
        cv2.circle(canvas, center, int(round(cand.radius)), color, thickness)

def top1_patch_margin_ok(xp: float, yp: float, radius: float, patch_shape: Tuple[int, int], margin: float) -> bool:
    if margin <= 0:
        return True
    h, w = patch_shape[:2]
    return xp - radius >= margin and yp - radius >= margin and (xp + radius <= w - margin) and (yp + radius <= h - margin)

def top1_run_edge_drawing_patch(patch_img: np.ndarray, patch_mask: np.ndarray, x0: int, y0: int, patch_index: int, patch_angle_deg: float, all_segment_points_global: List[np.ndarray], debug_canvas: np.ndarray, cfg: Dict[str, Any]) -> Tuple[List[Tuple[str, float, float, float, float, float, float, float, np.ndarray, int, float]], int]:
    """在一个局部 patch 内运行 EdgeDrawing，并返回原始候选。

    原始候选统一携带椭圆轴信息：
    source, gx, gy, eq_radius, axis_ratio, major_axis, minor_axis, ellipse_angle, support_points, patch_index, patch_angle
    """
    if not top1_edge_drawing_available():
        return ([], 0)
    ed = cv2.ximgproc.createEdgeDrawing()
    ed.detectEdges(patch_img)
    segments = top1_get_edge_segments(ed)
    raw_candidates: List[Tuple[str, float, float, float, float, float, float, float, np.ndarray, int, float]] = []
    all_pts_local: List[np.ndarray] = []
    for seg in segments:
        if seg.shape[0] < int(cfg['edge'].get('min_segment_points', 12)):
            continue
        all_pts_local.append(seg)
        pts_i = np.round(seg).astype(np.int32).reshape(-1, 1, 2)
        pts_global = seg + np.array([x0, y0], dtype=np.float32)
        all_segment_points_global.append(pts_global)
        if pts_i.shape[0] >= 5:
            try:
                ellipse = cv2.fitEllipse(pts_i)
                (ex, ey), (a, b), _ = ellipse
                if a > 0 and b > 0:
                    major, minor, ell_angle = top1_normalize_ellipse_axes(float(a), float(b), float(ellipse[2]))
                    r = 0.25 * (major + minor)
                    ar = major / max(1e-06, minor)
                    raw_candidates.append(('edge_segment_ellipse', float(ex + x0), float(ey + y0), r, ar, major, minor, ell_angle, pts_global, patch_index, patch_angle_deg))
            except Exception:
                pass
        if pts_i.shape[0] >= 3:
            try:
                (cx, cy), r = cv2.minEnclosingCircle(pts_i)
                raw_candidates.append(('edge_segment_circle', float(cx + x0), float(cy + y0), float(r), 1.0, float(2 * r), float(2 * r), 0.0, pts_global, patch_index, patch_angle_deg))
            except Exception:
                pass
        cv2.polylines(debug_canvas, [np.round(seg + np.array([x0, y0])).astype(np.int32)], False, (255, 0, 0), 1)
    for raw in top1_get_edge_ellipses(ed):
        parsed = top1_parse_edge_ellipse(raw)
        if parsed is None:
            continue
        ex, ey, r, ar, major, minor, ell_angle, _ = parsed
        support = np.vstack(all_pts_local) + np.array([x0, y0], dtype=np.float32) if all_pts_local else np.zeros((0, 2), np.float32)
        raw_candidates.append(('edge_drawing_ellipse', float(ex + x0), float(ey + y0), float(r), float(ar), float(major), float(minor), float(ell_angle), support, patch_index, patch_angle_deg))
    if bool(cfg['edge'].get('use_segment_contours', True)) and all_pts_local:
        seg_mask = np.zeros(patch_img.shape[:2], dtype=np.uint8)
        for seg in all_pts_local:
            cv2.polylines(seg_mask, [np.round(seg).astype(np.int32)], False, 255, 1)
        k = int(cfg['edge'].get('segment_dilate_kernel', 1))
        if k > 1:
            kk = top1__odd(k, 1)
            seg_mask = cv2.dilate(seg_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kk, kk)), iterations=1)
        seg_mask = cv2.bitwise_and(seg_mask, patch_mask)
        contours, _ = cv2.findContours(seg_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        for contour in contours:
            if len(contour) < int(cfg['edge'].get('min_contour_points', 30)):
                continue
            pts = contour.reshape(-1, 2).astype(np.float32)
            pts_global = pts + np.array([x0, y0], dtype=np.float32)
            try:
                (cx, cy), r = cv2.minEnclosingCircle(contour)
                raw_candidates.append(('edge_contour_circle', float(cx + x0), float(cy + y0), float(r), 1.0, float(2 * r), float(2 * r), 0.0, pts_global, patch_index, patch_angle_deg))
            except Exception:
                pass
            if len(contour) >= 5:
                try:
                    ellipse = cv2.fitEllipse(contour)
                    (ex, ey), (a, b), _ = ellipse
                    if a > 0 and b > 0:
                        major, minor, ell_angle = top1_normalize_ellipse_axes(float(a), float(b), float(ellipse[2]))
                        r = 0.25 * (major + minor)
                        ar = major / max(1e-06, minor)
                        raw_candidates.append(('edge_contour_ellipse', float(ex + x0), float(ey + y0), r, ar, major, minor, ell_angle, pts_global, patch_index, patch_angle_deg))
                except Exception:
                    pass
    return (raw_candidates, len(segments))

def top1_radius_limits(edge: Dict[str, Any]) -> Tuple[float, float, float]:
    size_class = str(edge.get('anchor_size_class', 'any')).lower()
    if size_class == 'small':
        return (float(edge.get('small_radius_min_px', edge.get('radius_min_px', 24.0))), float(edge.get('small_radius_max_px', edge.get('radius_max_px', 58.0))), float(edge.get('small_expected_radius_px', edge.get('expected_radius_px', 40.0))))
    if size_class == 'large':
        return (float(edge.get('large_radius_min_px', edge.get('radius_min_px', 50.0))), float(edge.get('large_radius_max_px', edge.get('radius_max_px', 95.0))), float(edge.get('large_expected_radius_px', edge.get('expected_radius_px', 68.0))))
    return (float(edge.get('radius_min_px', 24.0)), float(edge.get('radius_max_px', 95.0)), float(edge.get('expected_radius_px', 46.0)))

def top1_resolve_candidate_center_radius(analysis: top1_AnalysisResult, cfg: Dict[str, Any]) -> Tuple[bool, float, float]:
    edge = cfg['edge']
    enabled = bool(edge.get('candidate_center_radius_filter', True))
    if bool(edge.get('candidate_center_radius_auto', True)):
        expected = 0.5 * (float(analysis.r_inner) + float(analysis.r_outer))
    else:
        expected = float(edge.get('candidate_center_radius_px', 0.0) or 0.0)
    tol = float(edge.get('candidate_center_radius_tolerance_px', 30.0))
    return (enabled and expected > 0, expected, tol)


def top1_measure_bright_inner_contrast(cand: top1_EdgeCandidate, analysis: top1_AnalysisResult, cfg: Dict[str, Any]) -> None:
    """测量候选圆内部亮度相对外围环带的对比度。"""
    validation = cfg.get('feature_intensity_validation', {})
    if not bool(validation.get('enabled', False)) or analysis.gray is None:
        return
    inner_ratio = max(0.05, float(validation.get('inner_radius_ratio', 0.70)))
    outer_inner_ratio = max(inner_ratio, float(validation.get('outer_ring_inner_ratio', 1.05)))
    outer_outer_ratio = max(outer_inner_ratio + 0.01, float(validation.get('outer_ring_outer_ratio', 1.35)))
    radius = max(float(cand.radius), 1.0)
    outer_radius = radius * outer_outer_ratio
    h, w = analysis.gray.shape[:2]
    x0 = max(0, int(math.floor(cand.x - outer_radius)))
    x1 = min(w, int(math.ceil(cand.x + outer_radius)) + 1)
    y0 = max(0, int(math.floor(cand.y - outer_radius)))
    y1 = min(h, int(math.ceil(cand.y + outer_radius)) + 1)
    if x1 <= x0 or y1 <= y0:
        return
    ys, xs = np.ogrid[y0:y1, x0:x1]
    distance2 = (xs.astype(np.float32) - float(cand.x)) ** 2 + (ys.astype(np.float32) - float(cand.y)) ** 2
    inner_mask = distance2 <= (radius * inner_ratio) ** 2
    outer_mask = (distance2 >= (radius * outer_inner_ratio) ** 2) & (distance2 <= (radius * outer_outer_ratio) ** 2)
    roi = analysis.gray[y0:y1, x0:x1]
    if not np.any(inner_mask) or not np.any(outer_mask):
        return
    cand.inner_mean_gray = float(np.mean(roi[inner_mask]))
    cand.outer_ring_mean_gray = float(np.mean(roi[outer_mask]))
    cand.bright_inner_contrast = float(cand.inner_mean_gray - cand.outer_ring_mean_gray)


def top1_candidate_reject_reason(cand: top1_EdgeCandidate, cfg: Dict[str, Any], analysis: top1_AnalysisResult, patch_shape: Tuple[int, int], xp: float, yp: float) -> str:
    edge = cfg['edge']
    if analysis.center is None or analysis.annulus_mask is None:
        return 'analysis_incomplete'
    h, w = analysis.annulus_mask.shape[:2]
    ix, iy = (int(round(cand.x)), int(round(cand.y)))
    if ix < 0 or iy < 0 or ix >= w or (iy >= h):
        return 'outside_image'
    if analysis.annulus_mask[iy, ix] == 0:
        return 'center_outside_annulus'
    if not top1_angle_in_range(cand.angle_deg, float(edge.get('angle_min_deg', 330.0)), float(edge.get('angle_max_deg', 55.0)), float(edge.get('min_angle_boundary_margin_deg', 0.0))):
        return 'center_outside_angle_or_near_boundary'
    shape_mode = str(edge.get('candidate_shape_mode', 'ellipse_preferred')).lower()
    if shape_mode == 'ellipse_only' and (not cand.is_ellipse):
        return 'candidate_not_ellipse'
    rmin, rmax, _ = top1_radius_limits(edge)
    if cand.radius < rmin:
        return 'radius_too_small'
    if cand.radius > rmax:
        return 'radius_too_large'
    center_filter, expected_center_r, center_tol = top1_resolve_candidate_center_radius(analysis, cfg)
    if center_filter and abs(cand.center_radius_px - expected_center_r) > center_tol:
        return 'center_radius_out_of_range'
    max_fit_rms = float(edge.get('max_fit_rms_px', 10.0))
    if cand.fit_rms_px > max_fit_rms:
        validation = cfg.get('feature_intensity_validation', {})
        rescue_enabled = bool(validation.get('bright_circle_fit_rescue_enabled', False))
        rescue_max_fit = float(validation.get('bright_circle_fit_rescue_max_fit_rms_px', max_fit_rms))
        rescue_min_coverage = float(validation.get('bright_circle_fit_rescue_min_arc_coverage', 1.0))
        rescue_max_axis_ratio = float(validation.get('bright_circle_fit_rescue_max_axis_ratio', 1.0))
        rescue_min_contrast = float(validation.get('bright_circle_fit_rescue_min_contrast', float('inf')))
        if rescue_enabled and cand.fit_rms_px <= rescue_max_fit and cand.arc_coverage >= rescue_min_coverage and cand.axis_ratio <= rescue_max_axis_ratio:
            top1_measure_bright_inner_contrast(cand, analysis, cfg)
        rescued = bool(
            rescue_enabled
            and cand.fit_rms_px <= rescue_max_fit
            and cand.arc_coverage >= rescue_min_coverage
            and cand.axis_ratio <= rescue_max_axis_ratio
            and cand.bright_inner_contrast is not None
            and cand.bright_inner_contrast >= rescue_min_contrast
        )
        if not rescued:
            return 'fit_rms_too_large'
    if cand.arc_coverage < float(edge.get('min_arc_coverage', 0.08)):
        return 'arc_coverage_too_low'
    if cand.axis_ratio > float(edge.get('max_axis_ratio', 2.0)):
        return 'axis_ratio_too_large'
    if cand.support_points < int(edge.get('min_circle_support_points', 10)):
        return 'support_points_too_low'
    if not top1_patch_margin_ok(xp, yp, cand.radius, patch_shape, float(edge.get('min_patch_margin_px', 0.0))):
        return 'near_patch_boundary'
    max_patch_offset = float(edge.get('max_candidate_center_offset_from_patch_center_px', 0.0))
    if max_patch_offset > 0 and cand.center_offset_from_patch_px > max_patch_offset:
        return 'center_far_from_patch_center'
    validation = cfg.get('feature_intensity_validation', {})
    if bool(validation.get('enabled', False)):
        top1_measure_bright_inner_contrast(cand, analysis, cfg)
        if cand.bright_inner_contrast is None:
            return 'bright_inner_contrast_unavailable'
        if cand.bright_inner_contrast < float(validation.get('min_bright_inner_contrast', 12.0)):
            return 'bright_inner_contrast_too_low'
    return ''

def top1__angle_distance_deg(a: float, b: float) -> float:
    return abs(top1_wrap_to_period(float(a) - float(b), 360.0))

def top1_score_candidate(cand: top1_EdgeCandidate, cfg: Dict[str, Any], analysis: top1_AnalysisResult) -> float:
    """候选打分。

    v3 的重点：真实孔在图像里是椭圆，所以椭圆来源会得到奖励；
    同时仍然综合半径、拟合误差、圆弧覆盖、支持点、中心轨道、patch 中心偏移
    和候选内部亮斑相对外围环带的对比度。
    """
    edge = cfg['edge']
    rmin, rmax, expected_r = top1_radius_limits(edge)
    half_range = max(1.0, 0.5 * (rmax - rmin))
    radius_score = max(0.0, 1.0 - abs(cand.radius - expected_r) / half_range)
    fit_score = max(0.0, 1.0 - cand.fit_rms_px / max(1.0, float(edge.get('max_fit_rms_px', 10.0))))
    coverage_score = min(1.0, cand.arc_coverage / max(1e-06, float(edge.get('min_arc_coverage', 0.1))))
    support_score = min(1.0, cand.support_points / max(1.0, float(edge.get('min_circle_support_points', 12)) * 2.0))
    center_filter, expected_center_r, center_tol = top1_resolve_candidate_center_radius(analysis, cfg)
    if center_filter:
        center_score = max(0.0, 1.0 - abs(cand.center_radius_px - expected_center_r) / max(1.0, center_tol))
    else:
        center_score = 1.0
    max_patch_offset = max(1.0, float(edge.get('max_candidate_center_offset_from_patch_center_px', 45.0)))
    patch_center_score = max(0.0, 1.0 - cand.center_offset_from_patch_px / max_patch_offset)
    expected_axis = float(edge.get('axis_ratio_expected', 1.35))
    axis_tol = max(1e-06, float(edge.get('axis_ratio_tolerance', 0.9)))
    axis_score = max(0.0, 1.0 - abs(cand.axis_ratio - expected_axis) / axis_tol)
    shape_mode = str(edge.get('candidate_shape_mode', 'ellipse_preferred')).lower()
    if cand.is_ellipse:
        source_score = 1.0
    elif shape_mode == 'ellipse_preferred':
        source_score = max(0.0, 1.0 - float(edge.get('circle_source_penalty', 0.06)))
    else:
        source_score = 0.8
    validation = cfg.get('feature_intensity_validation', {})
    contrast_full_scale = max(1e-06, float(validation.get('score_full_bright_inner_contrast', 100.0)))
    contrast_score = 0.0
    if cand.bright_inner_contrast is not None:
        contrast_score = float(np.clip(cand.bright_inner_contrast / contrast_full_scale, 0.0, 1.0))
    patch_pref_score = 0.0
    preferred_patch = edge.get('preferred_patch_index', None)
    if preferred_patch is not None:
        try:
            preferred_patch_int = int(preferred_patch)
            patch_pref_score = max(0.0, 1.0 - abs(cand.patch_index - preferred_patch_int))
        except Exception:
            patch_pref_score = 0.0
    angle_pref_score = 0.0
    preferred_angle = edge.get('preferred_anchor_angle_deg', None)
    if preferred_angle is not None:
        angle_tol = max(1.0, float(edge.get('preferred_anchor_angle_tolerance_deg', 20.0)))
        angle_pref_score = max(0.0, 1.0 - top1__angle_distance_deg(cand.angle_deg, float(preferred_angle)) / angle_tol)
    score = float(edge.get('score_weight_radius', 0.2)) * radius_score + float(edge.get('score_weight_fit', 0.22)) * fit_score + float(edge.get('score_weight_coverage', 0.18)) * coverage_score + float(edge.get('score_weight_support', 0.12)) * support_score + float(edge.get('score_weight_center', 0.12)) * center_score + float(edge.get('score_weight_patch_center', 0.06)) * patch_center_score + float(edge.get('score_weight_axis_ratio', 0.08)) * axis_score + float(edge.get('score_weight_source', 0.08)) * source_score + float(validation.get('score_weight_bright_inner_contrast', 0.0)) * contrast_score + float(edge.get('preferred_patch_weight', 0.0)) * patch_pref_score + float(edge.get('preferred_anchor_angle_weight', 0.0)) * angle_pref_score
    if cand.is_ellipse:
        score += float(edge.get('ellipse_source_bonus', 0.12))
    return float(score)

def top1_candidate_rank_key(cand: top1_EdgeCandidate, cfg: Dict[str, Any]) -> Tuple[bool, float]:
    edge = cfg['edge']
    preferred_min_arc_coverage = max(
        float(edge.get('min_arc_coverage', 0.0)),
        float(edge.get('preferred_min_arc_coverage', edge.get('min_arc_coverage', 0.0))),
    )
    return (cand.arc_coverage >= preferred_min_arc_coverage, cand.score)


def top1_nms_candidates(candidates: List[top1_EdgeCandidate], cfg: Dict[str, Any]) -> List[top1_EdgeCandidate]:
    edge = cfg['edge']
    center_dist = float(edge.get('candidate_nms_center_dist_px', 20.0))
    radius_diff = float(edge.get('candidate_nms_radius_diff_px', 12.0))
    selected: List[top1_EdgeCandidate] = []
    for cand in sorted(candidates, key=lambda c: top1_candidate_rank_key(c, cfg), reverse=True):
        duplicate = False
        for keep in selected:
            if math.hypot(cand.x - keep.x, cand.y - keep.y) <= center_dist and abs(cand.radius - keep.radius) <= radius_diff:
                duplicate = True
                break
        if not duplicate:
            selected.append(cand)
    return selected

def top1_detect_edge_anchor(analysis: top1_AnalysisResult, cfg: Dict[str, Any]) -> top1_AnalysisResult:
    analysis.diagnostic_stage = '候选圆检测'
    if analysis.gray is None or analysis.processed_gray is None or analysis.center is None or (analysis.annulus_mask is None):
        analysis.fail_reason = 'ANALYSIS_INCOMPLETE'
        return analysis
    if not top1_edge_drawing_available():
        analysis.fail_reason = 'EDGE_DRAWING_UNAVAILABLE_cv2_ximgproc_createEdgeDrawing_missing'
        return analysis
    edge_cfg = cfg['edge']
    base = analysis.gray if str(edge_cfg.get('input_source', 'processed_gray')).lower() == 'gray' else analysis.processed_gray
    patches = top1_generate_ring_scan_patches(analysis, cfg)
    analysis.patches = patches
    debug_canvas = cv2.cvtColor(analysis.gray, cv2.COLOR_GRAY2BGR)
    if analysis.angle_window_mask is not None:
        debug_canvas[analysis.angle_window_mask == 0] = (debug_canvas[analysis.angle_window_mask == 0] * 0.35).astype(np.uint8)
    raw_candidates: List[Tuple[str, float, float, float, float, float, float, float, np.ndarray, int, float, top1_PatchInfo]] = []
    total_segments = 0
    all_segment_points_global: List[np.ndarray] = []
    local_mask_radius = float(edge_cfg.get('patch_local_mask_radius_px', 62.0))
    # 橙色扫描辅助图元只影响 Debug 显示，不影响 patch 遍历和检测。
    draw_scan_patch_boxes = bool(edge_cfg.get('draw_scan_patch_boxes', True))
    draw_scan_patch_circles = bool(edge_cfg.get('draw_scan_patch_circles', True))
    draw_scan_patch_centers = bool(edge_cfg.get('draw_scan_patch_centers', True))
    draw_scan_patch_labels = bool(edge_cfg.get('draw_scan_patch_labels', True))
    for idx, patch in enumerate(patches):
        x0, y0, x1, y1 = (patch.x0, patch.y0, patch.x1, patch.y1)
        patch_base = base[y0:y1, x0:x1]
        patch_mask = analysis.angle_window_mask[y0:y1, x0:x1].copy() if analysis.angle_window_mask is not None else analysis.annulus_mask[y0:y1, x0:x1].copy()
        if local_mask_radius > 0:
            yy, xx = np.indices(patch_mask.shape[:2], dtype=np.float32)
            disk = (xx - (patch.cx - x0)) ** 2 + (yy - (patch.cy - y0)) ** 2 <= local_mask_radius ** 2
            patch_mask = np.where((patch_mask > 0) & disk, 255, 0).astype(np.uint8)
        patch_input = top1_prepare_edge_input(patch_base, patch_mask, cfg)
        if draw_scan_patch_boxes:
            cv2.rectangle(
                debug_canvas,
                (x0, y0),
                (x1, y1),
                (0, 165, 255),
                1,
            )
        if draw_scan_patch_circles and local_mask_radius > 0:
            cv2.circle(
                debug_canvas,
                (int(round(patch.cx)), int(round(patch.cy))),
                int(round(local_mask_radius)),
                (0, 165, 255),
                1,
            )
        if draw_scan_patch_centers:
            cv2.drawMarker(
                debug_canvas,
                (int(round(patch.cx)), int(round(patch.cy))),
                (0, 165, 255),
                cv2.MARKER_CROSS,
                12,
                1,
            )
        if draw_scan_patch_labels:
            cv2.putText(
                debug_canvas,
                f'scan_patch {patch.angle_deg:.1f}',
                (x0 + 3, max(15, y0 - 3)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.36,
                (0, 165, 255),
                1,
                cv2.LINE_AA,
            )
        patch_raw, seg_count = top1_run_edge_drawing_patch(patch_input, patch_mask, x0, y0, idx, patch.angle_deg, all_segment_points_global, debug_canvas, cfg)
        total_segments += seg_count
        for source, gx, gy, radius, axis_ratio, major_axis, minor_axis, ell_angle, support_points, patch_index, patch_angle_deg in patch_raw:
            raw_candidates.append((source, gx, gy, radius, axis_ratio, major_axis, minor_axis, ell_angle, support_points, patch_index, patch_angle_deg, patch))
    analysis.segments_count = total_segments
    analysis.candidates_raw_count = len(raw_candidates)
    accepted: List[top1_EdgeCandidate] = []
    reject_stats: Dict[str, int] = {}
    for source, gx, gy, radius, axis_ratio, major_axis, minor_axis, ell_angle, support_points, patch_index, patch_angle_deg, patch in raw_candidates:
        angle = top1_image_angle_deg(gx, gy, analysis.center)
        center_radius = float(math.hypot(gx - analysis.center[0], gy - analysis.center[1]))
        center_offset_from_patch = float(math.hypot(gx - patch.cx, gy - patch.cy))
        if top1_is_ellipse_source(source):
            fit_rms, coverage, support_count = top1_ellipse_support_metrics(support_points, gx, gy, major_axis, minor_axis, ell_angle, float(edge_cfg.get('support_tolerance_px', 4.0)))
        else:
            fit_rms, coverage, support_count = top1_support_metrics(support_points, gx, gy, radius, float(edge_cfg.get('support_tolerance_px', 4.0)))
        cand = top1_EdgeCandidate(x=float(gx), y=float(gy), radius=float(radius), angle_deg=float(angle), score=0.0, source=source, patch_index=int(patch_index), patch_angle_deg=float(patch_angle_deg), fit_rms_px=float(fit_rms), arc_coverage=float(coverage), support_points=int(support_count), axis_ratio=float(axis_ratio), center_radius_px=float(center_radius), center_offset_from_patch_px=float(center_offset_from_patch), major_axis_px=float(major_axis), minor_axis_px=float(minor_axis), ellipse_angle_deg=float(ell_angle), is_ellipse=bool(top1_is_ellipse_source(source)))
        reason = top1_candidate_reject_reason(cand, cfg, analysis, (patch.y1 - patch.y0, patch.x1 - patch.x0), gx - patch.x0, gy - patch.y0)
        if reason:
            cand.reject_reason = reason
            reject_stats[reason] = reject_stats.get(reason, 0) + 1
        else:
            cand.score = top1_score_candidate(cand, cfg, analysis)
            accepted.append(cand)
    accepted = top1_nms_candidates(accepted, cfg)
    accepted.sort(key=lambda c: top1_candidate_rank_key(c, cfg), reverse=True)
    analysis.reject_stats = reject_stats
    analysis.candidates = accepted
    if accepted:
        analysis.ok = True
        analysis.best_candidate = accepted[0]
        analysis.fail_reason = ''
        analysis.diagnostic_stage = '结果输出'
    else:
        top_reasons = ', '.join((f'{k}:{v}' for k, v in sorted(reject_stats.items(), key=lambda kv: kv[1], reverse=True)[:6]))
        analysis.ok = False
        analysis.fail_reason = 'TOP1_EDGE_CIRCLE_NOT_FOUND' + (f' | rejects {top_reasons}' if top_reasons else '')
        analysis.diagnostic_stage = '候选圆检测'
    if bool(edge_cfg.get('draw_all_candidates', True)):
        for cand in accepted[:int(edge_cfg.get('max_draw_candidates', 80))]:
            top1_draw_candidate_shape(debug_canvas, cand, (255, 0, 255), 1)
            cv2.putText(debug_canvas, f'{cand.score:.2f}', (int(cand.x) + 4, int(cand.y) - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (255, 0, 255), 1)
    if analysis.best_candidate:
        b = analysis.best_candidate
        bp = (int(round(b.x)), int(round(b.y)))
        top1_draw_candidate_shape(debug_canvas, b, (0, 255, 0), 3)
        cv2.circle(debug_canvas, bp, 4, (0, 255, 0), -1)
        cv2.line(debug_canvas, (int(round(analysis.center[0])), int(round(analysis.center[1]))), bp, (0, 255, 0), 2)
        cv2.putText(debug_canvas, f'best {b.source} {b.angle_deg:.2f} deg', (bp[0] + 8, bp[1] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 255, 0), 2)
    status = f'edge candidates={len(accepted)} raw={len(raw_candidates)} segments={total_segments} patches={len(patches)}'
    cv2.putText(debug_canvas, status, (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 255, 0) if accepted else (0, 0, 255), 2)
    if reject_stats:
        text = 'rejects ' + '; '.join((f'{k}:{v}' for k, v in sorted(reject_stats.items(), key=lambda kv: kv[1], reverse=True)[:6]))
        cv2.putText(debug_canvas, text[:160], (12, 58), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 255, 255), 1)
    analysis.debug_edge_canvas = debug_canvas
    return analysis

def top1_analyze_image(image_path: str, cfg: Dict[str, Any]) -> top1_AnalysisResult:
    def run_once(run_cfg: Dict[str, Any]) -> top1_AnalysisResult:
        analysis = top1_AnalysisResult(False, str(image_path), patches=[], candidates=[], reject_stats={}, debug_paths={})
        analysis.diagnostic_stage = '读取图片'
        image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
        if image is None:
            analysis.fail_reason = 'IMAGE_NOT_FOUND_OR_UNREADABLE'
            return analysis
        analysis.image = image
        analysis.diagnostic_stage = '图像预处理'
        gray, processed = top1_preprocess_image(image, run_cfg)
        analysis.gray = gray
        analysis.processed_gray = processed
        analysis.diagnostic_stage = '内圆定位与精修'
        center_res = top1_detect_main_center(processed, run_cfg)
        analysis.center_result = center_res
        if not center_res.ok:
            analysis.fail_reason = center_res.fail_reason or 'CENTER_NOT_FOUND'
            return analysis
        if center_res.score < float(run_cfg['common'].get('min_center_score', 0.15)):
            analysis.fail_reason = 'CENTER_SCORE_TOO_LOW'
            return analysis
        analysis.center = (center_res.cx, center_res.cy)
        analysis.diagnostic_stage = '创建内圆环形检测区域'
        try:
            r_inner, r_outer, _ = top1_resolve_feature_radii(gray.shape, analysis.center, run_cfg)
        except Exception:
            analysis.fail_reason = 'ANNULUS_INVALID'
            return analysis
        analysis.r_inner = r_inner
        analysis.r_outer = r_outer
        analysis.annulus_mask = top1_build_annulus_mask(gray.shape, analysis.center, r_inner, r_outer)
        start = float(run_cfg['edge'].get('angle_min_deg', 330.0))
        end = float(run_cfg['edge'].get('angle_max_deg', 55.0))
        analysis.angle_window_mask = top1_build_angle_window_mask(gray.shape, analysis.center, analysis.annulus_mask, start, end)
        analysis.diagnostic_stage = '候选圆检测与筛选'
        return top1_detect_edge_anchor(analysis, run_cfg)

    analysis = run_once(cfg)
    recovery = cfg.get('recovery', {})
    if analysis.ok or not bool(recovery.get('enabled', False)):
        return analysis

    recovery_overrides = recovery.get('overrides', {})
    if not isinstance(recovery_overrides, dict) or not recovery_overrides:
        return analysis
    recovery_cfg = top1_deep_update(cfg, recovery_overrides)
    recovered = run_once(recovery_cfg)
    if recovered.ok:
        recovered.recovery_applied = str(recovery.get('name', 'failure_recovery'))
        return recovered
    return analysis


def top1_diagnostic_hint(stage: str, fail_reason: str) -> str:
    """Return a concise operator hint without changing the raw failure code."""
    reason = str(fail_reason or '')
    if reason == 'IMAGE_NOT_FOUND_OR_UNREADABLE':
        return '图片读取失败：检查原图路径、文件权限和BMP/JPG文件是否完整。'
    if stage == '内圆定位与精修' or reason.startswith('CENTER_'):
        return '内圆定位阶段失败：检查中心ROI、暗区百分位/阈值、光照和内孔是否完整。'
    if reason == 'CENTER_SCORE_TOO_LOW':
        return '内圆定位评分不足：检查中心是否偏离图像中心，以及中心暗区参数。'
    if reason == 'ANNULUS_INVALID':
        return '内圆环形区域无效：检查roi.r_feature_inner_px和r_feature_outer_px。'
    if reason.startswith('EDGE_DRAWING_UNAVAILABLE'):
        return '候选圆检测未启动：当前OpenCV缺少ximgproc EdgeDrawing组件。'
    if reason == 'ANALYSIS_INCOMPLETE':
        return '算法输入链路不完整：请检查前一步是否已成功生成内圆和检测区域。'
    if reason.startswith('TOP1_EDGE_CIRCLE_NOT_FOUND'):
        return '候选圆检测阶段失败：候选可能被半径、覆盖率、拟合误差、支持点或亮斑对比度过滤；请查看reject_stats。'
    if reason:
        return f'{stage}失败：请查看原始错误码和对应中间调试图。'
    return ''


def top1_diagnostic_stage_code(stage: str) -> str:
    """ASCII label for OpenCV overlays (OpenCV's default font has no CJK glyphs)."""
    return {
        '未开始': 'NOT_STARTED',
        '读取图片': 'READ_IMAGE',
        '图像预处理': 'PREPROCESS',
        '内圆定位与精修': 'INNER_CIRCLE',
        '创建内圆环形检测区域': 'BUILD_INNER_RING',
        '候选圆检测': 'CANDIDATE_CIRCLES',
        '结果输出': 'RESULT_OUTPUT',
    }.get(str(stage), 'UNKNOWN_STAGE')


def top1_result_from_analysis(
    analysis: top1_AnalysisResult,
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    """生成 config1 结果，不再依赖基准图。

    角度定义：
    - 竖直向上为 0°；
    - 顺时针增加；
    - measured_angle_deg 为检测到的锚点角度；
    - specified_angle_deg 为 config1 手动输入的目标角度；
    - angle_deg / periodic_error_deg = measured - specified；
    - 由于盖板具有 60° 周期，误差被归一化到 [-30°, 30°)。
    """
    angle_cfg = cfg.get('angle', {})
    specified_angle = float(angle_cfg.get('specified_angle_deg', 0.0)) % 360.0
    period = float(cfg.get('edge', {}).get('period_deg', 60.0))
    if period <= 0:
        raise ValueError('edge.period_deg 必须大于 0')

    center_res = analysis.center_result
    prior_x = None
    prior_y = None
    prior_radius = None
    final_x = None
    final_y = None
    final_radius = None
    refine_coverage = None
    refine_fit_rms = None
    refine_support_points = 0
    refine_offset = None
    if center_res is not None:
        prior_x = float(center_res.prior_cx if center_res.prior_cx is not None else center_res.cx)
        prior_y = float(center_res.prior_cy if center_res.prior_cy is not None else center_res.cy)
        prior_radius = float(center_res.prior_radius if center_res.prior_radius is not None else center_res.radius)
        refine_coverage = float(center_res.radial_coverage)
        refine_fit_rms = (
            float(center_res.radial_fit_rms)
            if center_res.radial_fit_rms is not None else None
        )
        refine_support_points = int(center_res.radial_support_points)
        refine_offset = (
            float(center_res.radial_offset_from_prior)
            if center_res.radial_offset_from_prior is not None else None
        )
        if center_res.ok:
            final_x = float(center_res.cx)
            final_y = float(center_res.cy)
            final_radius = float(center_res.radius)

    common_result: Dict[str, Any] = {
        'cover_type': 'top1',
        'angle_convention': top1_ANGLE_CONVENTION,
        'specified_angle_deg': float(specified_angle),
        'specified_angle_mod_period_deg': float(specified_angle % period),
        'period_deg': float(period),
        'periodic_error_definition': 'measured_angle_deg - specified_angle_deg; clockwise positive',
        'periodic_error_range': f'[-{period / 2.0:.1f}, {period / 2.0:.1f})',
        'image_path': str(analysis.image_path),
        'center_prior_x': prior_x,
        'center_prior_y': prior_y,
        'center_final_x': final_x,
        'center_final_y': final_y,
        'center_final_radius_px': final_radius,
        'center_refine_coverage': refine_coverage,
        'center_refine_fit_rms_px': refine_fit_rms,
        'center_refine_support_points': refine_support_points,
        'center_refine_offset_from_prior_px': refine_offset,
        'diagnostic_stage': analysis.diagnostic_stage,
        'diagnostic_stage_code': top1_diagnostic_stage_code(analysis.diagnostic_stage),
        'diagnostic_hint': top1_diagnostic_hint(analysis.diagnostic_stage, analysis.fail_reason),
        'recovery_applied': analysis.recovery_applied or None,
    }

    if not analysis.ok or analysis.best_candidate is None or analysis.center is None:
        return {
            **common_result,
            'ok': False,
            'center_px': (
                [float(analysis.center[0]), float(analysis.center[1])]
                if analysis.center else [0.0, 0.0]
            ),
            'angle_deg': 0.0,
            'periodic_error_deg': 0.0,
            'correction_angle_deg': 0.0,
            'measured_angle_deg': None,
            'current_edge_angle_deg': None,
            'edge_circle_x': None,
            'edge_circle_y': None,
            'edge_circle_radius': None,
            'edge_ellipse_major_axis_px': None,
            'edge_ellipse_minor_axis_px': None,
            'edge_ellipse_angle_deg': None,
            'edge_is_ellipse': None,
            'score': 0.0,
            'edge_candidates': len(analysis.candidates or []),
            'edge_raw_candidates': int(analysis.candidates_raw_count),
            'edge_segments': int(analysis.segments_count),
            'patches': len(analysis.patches or []),
            'reject_stats': analysis.reject_stats or {},
            'debug_paths': analysis.debug_paths or {},
            'fail_reason': analysis.fail_reason,
            'preprocess': {
                'clahe_used': False,
                'blur_kernel': int(cfg['common'].get('blur_kernel', 5)),
                'patch_method': str(cfg['edge'].get('patch_method', 'ring_angle_scan')),
                'scan_angle_start_deg': cfg['edge'].get('scan_angle_start_deg', None),
                'scan_angle_end_deg': cfg['edge'].get('scan_angle_end_deg', None),
                'scan_angle_step_deg': float(cfg['edge'].get('scan_angle_step_deg', 3.0)),
                'edge_input_source': str(cfg['edge'].get('input_source', 'processed_gray')),
                'edge_input_filter': str(cfg['edge'].get('input_filter', 'none')),
                'candidate_shape_mode': str(cfg['edge'].get('candidate_shape_mode', 'ellipse_preferred')),
            },
        }

    cand = analysis.best_candidate
    measured_angle = float(cand.angle_deg) % 360.0
    periodic_error = top1_periodic_angle_error(
        measured_angle_deg=measured_angle,
        specified_angle_deg=specified_angle,
        period_deg=period,
    )

    return {
        **common_result,
        'ok': True,
        'center_px': [float(analysis.center[0]), float(analysis.center[1])],
        'angle_deg': float(periodic_error),
        'periodic_error_deg': float(periodic_error),
        'correction_angle_deg': float(-periodic_error),
        'measured_angle_deg': float(measured_angle),
        'current_edge_angle_deg': float(measured_angle),
        'edge_circle_x': float(cand.x),
        'edge_circle_y': float(cand.y),
        'edge_circle_radius': float(cand.radius),
        'edge_circle_source': cand.source,
        'edge_ellipse_major_axis_px': float(cand.major_axis_px),
        'edge_ellipse_minor_axis_px': float(cand.minor_axis_px),
        'edge_ellipse_angle_deg': float(cand.ellipse_angle_deg),
        'edge_is_ellipse': bool(cand.is_ellipse),
        'edge_fit_rms_px': float(cand.fit_rms_px),
        'edge_arc_coverage': float(cand.arc_coverage),
        'edge_support_points': int(cand.support_points),
        'edge_axis_ratio': float(cand.axis_ratio),
        'edge_center_radius_px': float(cand.center_radius_px),
        'center_offset_from_patch_px': float(cand.center_offset_from_patch_px),
        'inner_mean_gray': cand.inner_mean_gray,
        'outer_ring_mean_gray': cand.outer_ring_mean_gray,
        'bright_inner_contrast': cand.bright_inner_contrast,
        'patch_angle_deg': float(cand.patch_angle_deg),
        'score': float(cand.score),
        'edge_candidates': len(analysis.candidates or []),
        'edge_raw_candidates': int(analysis.candidates_raw_count),
        'edge_segments': int(analysis.segments_count),
        'patches': len(analysis.patches or []),
        'reject_stats': analysis.reject_stats or {},
        'debug_paths': analysis.debug_paths or {},
        'fail_reason': '',
        'preprocess': {
            'clahe_used': False,
            'blur_kernel': int(cfg['common'].get('blur_kernel', 5)),
            'patch_method': str(cfg['edge'].get('patch_method', 'ring_angle_scan')),
            'edge_input_source': str(cfg['edge'].get('input_source', 'processed_gray')),
            'edge_input_filter': str(cfg['edge'].get('input_filter', 'none')),
        },
    }

def top1_draw_center_debug(analysis: top1_AnalysisResult) -> np.ndarray:
    canvas = cv2.cvtColor(analysis.gray, cv2.COLOR_GRAY2BGR)
    cr = analysis.center_result
    if cr and cr.contour is not None:
        cv2.drawContours(canvas, [cr.contour.astype(np.int32)], -1, (0, 255, 255), 2)
    if cr:
        cpt = (int(round(cr.cx)), int(round(cr.cy)))
        cv2.drawMarker(canvas, cpt, (0, 0, 255), cv2.MARKER_CROSS, 32, 2)
        cv2.circle(canvas, cpt, int(round(cr.radius)), (0, 128, 255), 2)
        cv2.putText(canvas, f'cx={cr.cx:.2f}, cy={cr.cy:.2f}', (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 2)
        cv2.putText(canvas, f'center_score={cr.score:.3f}, method={cr.method}', (20, 78), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 255), 2)
    return canvas


def top1_draw_center_radial_edges(analysis: top1_AnalysisResult) -> np.ndarray:
    """显示粗中心、径向边缘点、离群点和最终外缘拟合圆。"""
    canvas = cv2.cvtColor(analysis.gray, cv2.COLOR_GRAY2BGR)
    cr = analysis.center_result
    if cr is None:
        return canvas

    if cr.radial_points is not None:
        for x, y in np.asarray(cr.radial_points).reshape(-1, 2):
            cv2.circle(canvas, (int(round(x)), int(round(y))), 1, (0, 255, 0), -1)
    if cr.radial_rejected_points is not None:
        for x, y in np.asarray(cr.radial_rejected_points).reshape(-1, 2):
            cv2.circle(canvas, (int(round(x)), int(round(y))), 2, (0, 165, 255), -1)

    prior_x = float(cr.prior_cx if cr.prior_cx is not None else cr.cx)
    prior_y = float(cr.prior_cy if cr.prior_cy is not None else cr.cy)
    cv2.drawMarker(
        canvas,
        (int(round(prior_x)), int(round(prior_y))),
        (0, 0, 255),
        cv2.MARKER_CROSS,
        28,
        2,
    )
    if cr.ok:
        final_center = (int(round(cr.cx)), int(round(cr.cy)))
        cv2.drawMarker(canvas, final_center, (255, 0, 0), cv2.MARKER_TILTED_CROSS, 28, 2)
        cv2.circle(canvas, final_center, int(round(cr.radius)), (255, 255, 0), 2)

    lines = [
        f'prior=({prior_x:.2f},{prior_y:.2f})',
        f'final=({cr.cx:.2f},{cr.cy:.2f}) r={cr.radius:.2f}' if cr.ok else f'final=FAILED {cr.fail_reason}',
        f'coverage={cr.radial_coverage:.3f} support={cr.radial_support_points}',
        f'rms={cr.radial_fit_rms:.3f}' if cr.radial_fit_rms is not None else 'rms=None',
    ]
    for index, line in enumerate(lines):
        cv2.putText(canvas, line, (20, 35 + index * 28), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 255), 2)
    return canvas


def top1_draw_annulus_debug(analysis: top1_AnalysisResult) -> np.ndarray:
    canvas = cv2.cvtColor(analysis.annulus_mask, cv2.COLOR_GRAY2BGR)
    if analysis.angle_window_mask is not None:
        canvas[analysis.angle_window_mask > 0] = (0, 255, 255)
    if analysis.center:
        c = (int(round(analysis.center[0])), int(round(analysis.center[1])))
        cv2.circle(canvas, c, int(round(analysis.r_inner)), (255, 0, 0), 2)
        cv2.circle(canvas, c, int(round(analysis.r_outer)), (255, 0, 0), 2)
    cv2.putText(canvas, 'annulus + angle window', (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
    return canvas


def top1_draw_result(analysis: top1_AnalysisResult, result: Dict[str, Any], cfg: Dict[str, Any]) -> np.ndarray:
    """绘制 config1 最终结果。

    绿色线：检测到的锚点方向。
    青色线：config1.angle.specified_angle_deg 手动指定的目标方向。
    最终角度：检测角度 - 指定角度，并按 60° 周期归一化。
    """
    canvas = analysis.image.copy()
    center_i: Optional[Tuple[int, int]] = None

    if analysis.center:
        center_i = (
            int(round(analysis.center[0])),
            int(round(analysis.center[1])),
        )
        cv2.drawMarker(canvas, center_i, (0, 0, 255), cv2.MARKER_CROSS, 34, 2)
        if analysis.r_inner > 0:
            cv2.circle(canvas, center_i, int(round(analysis.r_inner)), (0, 255, 255), 2)
            cv2.circle(canvas, center_i, int(round(analysis.r_outer)), (0, 255, 255), 2)

    # Show the actual Top1 inner-circle geometry in the final result image.
    # The contour is the dark inner-hole contour used for the initial center;
    # the blue circle is the final radial inner fit.  These overlays are
    # diagnostic only and do not affect scoring or the reported angle.
    draw_cfg = cfg.get('output', {}).get('output_images', {})
    center_result = analysis.center_result
    if center_result is not None and bool(draw_cfg.get('draw_inner_center_contour', True)):
        contour = center_result.contour
        if contour is not None and len(contour) >= 2:
            cv2.drawContours(canvas, [np.asarray(contour, dtype=np.int32)], -1, (255, 255, 0), 3)
            cv2.putText(
                canvas,
                'inner contour',
                (int(round(center_result.cx)) + 12, int(round(center_result.cy)) - 18),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.58,
                (255, 255, 0),
                2,
                cv2.LINE_AA,
            )
    if center_result is not None and center_result.ok and bool(draw_cfg.get('draw_inner_center_fit', True)):
        fit_center = (int(round(center_result.cx)), int(round(center_result.cy)))
        fit_radius = int(round(center_result.radius))
        if fit_radius > 0:
            cv2.circle(canvas, fit_center, fit_radius, (255, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(
                canvas,
                f'inner fit r={center_result.radius:.1f}px',
                (fit_center[0] + 12, fit_center[1] + 22),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.58,
                (255, 0, 0),
                2,
                cv2.LINE_AA,
            )

    if analysis.angle_window_mask is not None:
        overlay = canvas.copy()
        overlay[analysis.angle_window_mask > 0] = (
            overlay[analysis.angle_window_mask > 0] * 0.6
            + np.array([0, 255, 255]) * 0.4
        ).astype(np.uint8)
        canvas = cv2.addWeighted(overlay, 0.35, canvas, 0.65, 0)

    edge_cfg = cfg.get('edge', {})
    patch_radius = int(round(float(edge_cfg.get('patch_local_mask_radius_px', 62.0))))
    draw_scan_patch_boxes = bool(edge_cfg.get('draw_scan_patch_boxes', True))
    draw_scan_patch_circles = bool(edge_cfg.get('draw_scan_patch_circles', True))
    draw_scan_patch_centers = bool(edge_cfg.get('draw_scan_patch_centers', True))
    draw_scan_patch_labels = bool(edge_cfg.get('draw_scan_patch_labels', True))

    for p in analysis.patches or []:
        if draw_scan_patch_boxes:
            cv2.rectangle(
                canvas,
                (p.x0, p.y0),
                (p.x1, p.y1),
                (0, 165, 255),
                1,
            )
        if draw_scan_patch_circles and patch_radius > 0:
            cv2.circle(
                canvas,
                (int(round(p.cx)), int(round(p.cy))),
                patch_radius,
                (0, 165, 255),
                1,
            )
        if draw_scan_patch_centers:
            cv2.drawMarker(
                canvas,
                (int(round(p.cx)), int(round(p.cy))),
                (0, 165, 255),
                cv2.MARKER_CROSS,
                12,
                1,
            )
        if draw_scan_patch_labels:
            cv2.putText(
                canvas,
                f'scan_patch {p.angle_deg:.1f}',
                (p.x0 + 3, max(15, p.y0 - 3)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.36,
                (0, 165, 255),
                1,
                cv2.LINE_AA,
            )

    for cand in (analysis.candidates or [])[:20]:
        top1_draw_candidate_shape(canvas, cand, (255, 0, 255), 1)

    # 先画手动指定角度线，避免盖住检测结果。
    specified_angle = float(result.get('specified_angle_deg', 0.0)) % 360.0
    if center_i is not None:
        line_length = float(analysis.r_outer)
        if line_length <= 0 and analysis.best_candidate is not None:
            line_length = float(analysis.best_candidate.center_radius_px)
        line_length = max(line_length, 80.0)
        rad = math.radians(specified_angle)
        target_point = (
            int(round(center_i[0] + math.sin(rad) * line_length)),
            int(round(center_i[1] - math.cos(rad) * line_length)),
        )
        specified_color = (255, 255, 0)
        cv2.line(canvas, center_i, target_point, specified_color, 2, cv2.LINE_AA)
        cv2.circle(canvas, target_point, 5, specified_color, -1, cv2.LINE_AA)
        cv2.putText(
            canvas,
            f'specified {specified_angle:.2f} deg',
            (target_point[0] + 8, target_point[1] - 8),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.62,
            specified_color,
            2,
            cv2.LINE_AA,
        )

    if analysis.best_candidate:
        b = analysis.best_candidate
        bp = (int(round(b.x)), int(round(b.y)))
        top1_draw_candidate_shape(canvas, b, (0, 255, 0), 3)
        cv2.circle(canvas, bp, 4, (0, 255, 0), -1)
        if center_i is not None:
            cv2.line(canvas, center_i, bp, (0, 255, 0), 2, cv2.LINE_AA)
        # Green annotation must show the candidate's actual image angle.
        # The signed periodic error is kept in the red diagnostic text and
        # must not replace the measured angle on the selected feature.
        measured_angle = result.get('measured_angle_deg')
        actual_angle = 0.0 if measured_angle is None else float(measured_angle)
        cv2.putText(
            canvas,
            f'actual_angle {actual_angle:.2f} deg',
            (bp[0] + 8, bp[1] - 8),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (0, 255, 0),
            2,
            cv2.LINE_AA,
        )
        if b.bright_inner_contrast is not None:
            cv2.putText(
                canvas,
                f'bright_inner_contrast {b.bright_inner_contrast:.1f}',
                (bp[0] + 8, bp[1] + 18),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.52,
                (0, 255, 0),
                2,
                cv2.LINE_AA,
            )

    measured_value = result.get('measured_angle_deg')
    measured_text = 'None' if measured_value is None else f'{float(measured_value):.3f}'
    lines = [
        f"ok={result.get('ok')}",
        f"measured={measured_text} deg",
        f"specified={float(result.get('specified_angle_deg', 0.0)):.3f} deg",
        (
            f"periodic_error={float(result.get('periodic_error_deg', 0.0)):+.3f} deg "
            f"(measured-specified, CW+)"
        ),
        f"correction={float(result.get('correction_angle_deg', 0.0)):+.3f} deg",
        (
        f"period={float(result.get('period_deg', 60.0)):.1f} "
            f"candidates={result.get('edge_candidates')} "
            f"raw={result.get('edge_raw_candidates')} "
            f"segments={result.get('edge_segments')} "
            f"patches={result.get('patches')}"
        ),
        f"stage={result.get('diagnostic_stage_code', top1_diagnostic_stage_code(analysis.diagnostic_stage))}",
        f"fail={result.get('fail_reason', '')}",
        f"hint={result.get('diagnostic_hint', '')}",
    ]
    y = 30
    for line in lines:
        cv2.putText(
            canvas,
            line[:170],
            (20, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (0, 0, 255),
            2,
            cv2.LINE_AA,
        )
        y += 28
    return canvas

def top1_save_debug_images(analysis: top1_AnalysisResult, cfg: Dict[str, Any], result: Dict[str, Any], label: Optional[str]=None) -> Dict[str, str]:
    if analysis.image is None:
        return {}
    debug_root = Path(str(cfg['output'].get('debug_dir', 'debug_edge_ring_scan')))
    stem = label or Path(str(analysis.image_path)).stem or 'image'
    out_dir = debug_root / stem
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, str] = {}
    output_images = cfg.get('output', {}).get('output_images', {})
    if bool(output_images.get('debug_gray', True)) and analysis.processed_gray is not None:
        paths['debug_gray'] = str(out_dir / 'debug_gray.png')
        cv2.imwrite(paths['debug_gray'], analysis.processed_gray)
    if bool(output_images.get('debug_center', True)) and analysis.center_result is not None and analysis.gray is not None:
        paths['debug_center'] = str(out_dir / 'debug_center.png')
        cv2.imwrite(paths['debug_center'], top1_draw_center_debug(analysis))
    if (
        bool(output_images.get('debug_center_radial_edges', True))
        and bool(cfg.get('center_refine', {}).get('enabled', False))
        and analysis.center_result is not None
        and analysis.gray is not None
    ):
        paths['debug_center_radial_edges'] = str(out_dir / 'debug_center_radial_edges.png')
        cv2.imwrite(paths['debug_center_radial_edges'], top1_draw_center_radial_edges(analysis))
    if bool(output_images.get('debug_annulus_mask', True)) and analysis.annulus_mask is not None:
        paths['debug_annulus_mask'] = str(out_dir / 'debug_annulus_mask.png')
        cv2.imwrite(paths['debug_annulus_mask'], top1_draw_annulus_debug(analysis))
    if bool(output_images.get('debug_edge_drawing', True)) and hasattr(analysis, 'debug_edge_canvas'):
        paths['debug_edge_drawing'] = str(out_dir / 'debug_edge_drawing.png')
        cv2.imwrite(paths['debug_edge_drawing'], analysis.debug_edge_canvas)
    if bool(output_images.get('result_annotated', cfg.get('output', {}).get('save_final_debug_image', True))):
        paths['result_annotated'] = str(out_dir / 'result_annotated.png')
        cv2.imwrite(paths['result_annotated'], top1_draw_result(analysis, result, cfg))
    paths['result_json'] = str(out_dir / 'result.json')
    result_with_paths = dict(result)
    result_with_paths['debug_paths'] = paths
    with open(paths['result_json'], 'w', encoding='utf-8') as f:
        json.dump(result_with_paths, f, ensure_ascii=False, indent=2)
    analysis.debug_paths = paths
    return paths



def top1_iter_images(folder: str) -> Iterable[str]:
    exts = {'.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff'}
    for p in sorted(Path(folder).iterdir()):
        if p.is_file() and p.suffix.lower() in exts:
            yield str(p)

def top1_save_results(results: Sequence[Dict[str, Any]], cfg: Dict[str, Any], output_json: Optional[str], output_csv: Optional[str]) -> None:
    result_dir = Path(str(cfg['output'].get('result_dir', 'results_edge_ring_scan')))
    result_dir.mkdir(parents=True, exist_ok=True)
    if output_json is None:
        output_json = str(result_dir / 'results.json')
    if output_csv is None:
        output_csv = str(result_dir / 'results.csv')
    with open(output_json, 'w', encoding='utf-8') as f:
        json.dump(list(results), f, ensure_ascii=False, indent=2)
    if results:
        fields = sorted(set().union(*(r.keys() for r in results)))
        with open(output_csv, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for r in results:
                writer.writerow(r)


def top1_parse_args(argv: Optional[Sequence[str]]=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Top1 EdgeDrawing detector with manual specified angle. No reference image.'
    )
    parser.add_argument('--image', help='单张图片路径')
    parser.add_argument('--folder', help='批量检测文件夹')
    parser.add_argument('--config', help='配置文件路径')
    parser.add_argument('--cover-type', default='top1', help='兼容旧参数；本脚本只支持 top1')
    parser.add_argument('--output-json')
    parser.add_argument('--output-csv')
    return parser.parse_args(argv)


def top1_main(argv: Optional[Sequence[str]]=None) -> int:
    args = top1_parse_args(argv)
    cfg = top1_load_config(args.config)
    if str(args.cover_type).lower() != 'top1':
        print(json.dumps(
            {'ok': False, 'fail_reason': 'ONLY_TOP1_SUPPORTED_IN_RING_SCAN_VERSION'},
            ensure_ascii=False,
            indent=2,
        ))
        return 2

    targets: List[str] = []
    if args.image:
        targets.append(args.image)
    if args.folder:
        targets.extend(top1_iter_images(args.folder))
    if not targets:
        print(json.dumps(
            {'ok': False, 'fail_reason': 'no image or folder provided'},
            ensure_ascii=False,
            indent=2,
        ))
        return 2

    results: List[Dict[str, Any]] = []
    for image_path in targets:
        analysis = top1_analyze_image(image_path, cfg)
        result = top1_result_from_analysis(analysis, cfg)
        if bool(cfg['common'].get('debug', True)):
            paths = top1_save_debug_images(analysis, cfg, result)
            result['debug_paths'] = paths
        results.append(result)

    top1_save_results(results, cfg, args.output_json, args.output_csv)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all(r.get('ok') for r in results) else 1


# ===== config2 pipeline =====

# ===== config2 pipeline =====
"""
圆形盖板浅矩形孔角度检测——完整环形 ROI 版

核心原则：
1. 中心暗孔连通域拟合椭圆，得到稳定圆心。
2. 只使用完整 360° 环形 ROI，不再使用固定扇区裁剪图像。
3. 不使用 CLAHE；保留一次高斯模糊抑制金属细颗粒。
4. 使用 Scharr 边缘 + 大尺度背景差分融合响应。
5. 在完整环带中一次提取所有矩形候选，NMS 去重。
6. 使用 60° 周期一致性验证候选，最终角度取周期内最高分矩形的中心角。

角度定义：
- 竖直向上为 0°。
- 图像坐标系中顺时针为正。
- 六个方形孔完全相同时，可靠输出是 angle mod 60°；绝对 0~360°存在六重对称歧义。
"""
import argparse
import csv
import json
import math
import os
import sys
from pathlib import Path
from typing import Any
import cv2 as cv
import numpy as np
rect_IMAGE_EXTENSIONS = {'.bmp', '.jpg', '.jpeg', '.png', '.tif', '.tiff'}
rect_DEFAULT_CONFIG_FILENAME = 'config.json'

def rect__resolve_config_path(config_path: str | None=None) -> Path:
    if config_path:
        path = Path(config_path).expanduser()
        path = (Path.cwd() / path).resolve() if not path.is_absolute() else path.resolve()
    else:
        path = Path(__file__).resolve().with_name(rect_DEFAULT_CONFIG_FILENAME)
    if not path.is_file():
        raise FileNotFoundError(f'配置文件不存在：{path}。请把 {rect_DEFAULT_CONFIG_FILENAME} 放在程序同目录，或使用 --config 指定。')
    return path

def rect__validate_config(cfg: dict[str, Any], config_file: Path) -> None:
    required = ('input_path', 'output_dir', 'outer_dark_ring_center', 'feature_ring', 'local_enhance', 'rect_feature', 'score', 'periodic', 'angle', 'debug')
    missing = [name for name in required if name not in cfg]
    if missing:
        raise KeyError(f"配置文件缺少必要字段：{', '.join(missing)}；文件：{config_file}")

def rect_load_config(config_path: str | None=None) -> dict[str, Any]:
    """只读取外部 JSON，不使用程序内默认配置。"""
    config_file = rect__resolve_config_path(config_path)
    with config_file.open('r', encoding='utf-8') as file:
        cfg = json.load(file)
    if not isinstance(cfg, dict):
        raise ValueError(f'配置文件必须是 JSON object：{config_file}')
    rect__validate_config(cfg, config_file)
    config_dir = config_file.parent
    for key in ('input_path', 'output_dir'):
        raw = str(cfg.get(key, '')).strip()
        if not raw:
            continue
        path = Path(raw).expanduser()
        cfg[key] = str((config_dir / path).resolve() if not path.is_absolute() else path.resolve())
    outer_ring_cfg = cfg['outer_dark_ring_center']
    annulus_cfg = cfg['local_enhance']
    print(f'[CONFIG] loaded: {config_file}')
    print(f"[CONFIG] input_path: {cfg['input_path']}")
    print(f"[CONFIG] output_dir: {cfg['output_dir']}")
    print(f"[CONFIG] outer ring: threshold={outer_ring_cfg.get('gray_threshold_value')}, search={outer_ring_cfg.get('search_radius_min_px')}-{outer_ring_cfg.get('search_radius_max_px')}, expected={outer_ring_cfg.get('expected_radius_px')}")
    print(f"[CONFIG] annulus: full_360=true, clahe=false, blur={annulus_cfg.get('blur_ksize')}, response_percentile={annulus_cfg.get('response_percentile')}, morph={annulus_cfg.get('morph_kernel')}")
    return cfg

def rect_read_image(image_path: str) -> np.ndarray:
    if not os.path.exists(image_path):
        raise FileNotFoundError(f'图片不存在：{image_path}')
    data = np.fromfile(image_path, dtype=np.uint8)
    if data.size == 0:
        raise FileNotFoundError(f'图片为空或读取失败：{image_path}')
    image = cv.imdecode(data, cv.IMREAD_UNCHANGED)
    if image is None:
        raise RuntimeError(f'OpenCV 解码失败：{image_path}')
    return rect__to_bgr(image)

def rect_preprocess_gray(image: np.ndarray, config: dict[str, Any]) -> np.ndarray:
    """仅转灰度；中心和环带分别在自己的 ROI 内执行一次模糊。"""
    del config
    return rect__to_gray(image)

def rect__to_gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        gray = image
    elif image.ndim == 3 and image.shape[2] == 3:
        gray = cv.cvtColor(image, cv.COLOR_BGR2GRAY)
    elif image.ndim == 3 and image.shape[2] == 4:
        gray = cv.cvtColor(image, cv.COLOR_BGRA2GRAY)
    else:
        raise ValueError(f'不支持的图像格式：shape={image.shape}')
    if gray.dtype != np.uint8:
        gray = cv.normalize(gray, None, 0, 255, cv.NORM_MINMAX).astype(np.uint8)
    return gray

def rect__to_bgr(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return cv.cvtColor(image, cv.COLOR_GRAY2BGR)
    if image.ndim == 3 and image.shape[2] == 3:
        return image.copy()
    if image.ndim == 3 and image.shape[2] == 4:
        return cv.cvtColor(image, cv.COLOR_BGRA2BGR)
    raise ValueError(f'不支持的图像格式：shape={image.shape}')

def rect__imwrite_unicode(image_path: str, image: np.ndarray) -> None:
    suffix = Path(image_path).suffix or '.png'
    ok, buffer = cv.imencode(suffix, image)
    if not ok:
        raise RuntimeError(f'图像编码失败：{image_path}')
    Path(image_path).parent.mkdir(parents=True, exist_ok=True)
    buffer.tofile(image_path)

def rect__make_odd(value: int, minimum: int=1) -> int:
    value = max(int(value), int(minimum))
    return value if value % 2 == 1 else value + 1

def rect__optional_float(value: Any) -> float | None:
    return None if value is None else float(value)

def rect__fit_kernel_to_image(value: int, shape: tuple[int, ...], minimum: int=1) -> int:
    """将高斯核限制为不超过图像短边的合法奇数。"""
    k = rect__make_odd(value, minimum)
    limit = min(int(shape[0]), int(shape[1]))
    if limit <= 1:
        return 1
    max_odd = limit if limit % 2 == 1 else limit - 1
    return max(minimum, min(k, max_odd))

def rect__robust_normalize(values: np.ndarray, mask: np.ndarray) -> np.ndarray:
    valid = values[mask > 0]
    if valid.size == 0:
        return np.zeros(values.shape, dtype=np.float32)
    low = float(np.percentile(valid, 5.0))
    high = float(np.percentile(valid, 98.0))
    if high <= low + 1e-06:
        return np.zeros(values.shape, dtype=np.float32)
    normalized = np.clip((values.astype(np.float32) - low) / (high - low), 0.0, 1.0)
    normalized[mask == 0] = 0.0
    return normalized.astype(np.float32)

def rect_normalize_angle_360(angle_deg: float) -> float:
    return float(angle_deg) % 360.0

def rect_normalize_angle_signed(angle_deg: float) -> float:
    return (float(angle_deg) + 180.0) % 360.0 - 180.0

def rect_normalize_periodic_delta(delta_deg: float, period_deg: float) -> float:
    if period_deg <= 0:
        return rect_normalize_angle_signed(delta_deg)
    return (float(delta_deg) + period_deg / 2.0) % period_deg - period_deg / 2.0

def rect_periodic_distance_deg(a_deg: float, b_deg: float, period_deg: float) -> float:
    return abs(rect_normalize_periodic_delta(float(a_deg) - float(b_deg), period_deg))


class RectCenterDebugError(RuntimeError):
    """中心定位失败时携带已生成的中心中间图和诊断数据。"""
    def __init__(self, message: str, center_info: dict[str, Any] | None = None):
        super().__init__(message)
        self.center_info = center_info or {}


def rect__fit_circle(points: np.ndarray) -> tuple[float, float, float]:
    points = np.asarray(points, dtype=np.float64)
    if points.ndim != 2 or points.shape[0] < 3 or points.shape[1] != 2:
        raise ValueError('OUTER_RING_CIRCLE_NEEDS_AT_LEAST_THREE_POINTS')
    x = points[:, 0]
    y = points[:, 1]
    solution, _, rank, _ = np.linalg.lstsq(
        np.column_stack((2.0 * x, 2.0 * y, np.ones_like(x))),
        x * x + y * y,
        rcond=None,
    )
    if rank < 3:
        raise ValueError('OUTER_RING_CIRCLE_POINTS_DEGENERATE')
    cx, cy, constant = (float(solution[0]), float(solution[1]), float(solution[2]))
    radius_sq = constant + cx * cx + cy * cy
    if not math.isfinite(radius_sq) or radius_sq <= 0.0:
        raise ValueError('OUTER_RING_CIRCLE_RADIUS_INVALID')
    return (cx, cy, math.sqrt(radius_sq))


def rect__ransac_circle(
    points: np.ndarray,
    radius_min: float,
    radius_max: float,
    reject_px: float,
    trial_count: int = 1000,
) -> tuple[tuple[float, float, float], np.ndarray, float]:
    points = np.asarray(points, dtype=np.float64)
    if len(points) < 3:
        raise ValueError('OUTER_RING_TOO_FEW_POINTS_FOR_RANSAC')
    rng = np.random.default_rng(0)
    best_mask: np.ndarray | None = None
    best_score: tuple[int, float] | None = None
    for _ in range(max(1, int(trial_count))):
        try:
            model = rect__fit_circle(points[rng.choice(len(points), size=3, replace=False)])
        except ValueError:
            continue
        if not radius_min <= model[2] <= radius_max:
            continue
        residual = np.abs(np.hypot(points[:, 0] - model[0], points[:, 1] - model[1]) - model[2])
        inliers = residual <= reject_px
        score = (int(np.count_nonzero(inliers)), -float(np.mean(residual[inliers])) if np.any(inliers) else -float('inf'))
        if best_score is None or score > best_score:
            best_mask = inliers
            best_score = score
    if best_mask is None or np.count_nonzero(best_mask) < 3:
        raise ValueError('OUTER_RING_RANSAC_NO_VALID_MODEL')
    model = rect__fit_circle(points[best_mask])
    residual = np.abs(np.hypot(points[:, 0] - model[0], points[:, 1] - model[1]) - model[2])
    inliers = residual <= reject_px
    if np.count_nonzero(inliers) < 3:
        raise ValueError('OUTER_RING_RANSAC_REFINEMENT_REJECTED_ALL')
    model = rect__fit_circle(points[inliers])
    residual = np.abs(np.hypot(points[:, 0] - model[0], points[:, 1] - model[1]) - model[2])
    inliers = residual <= reject_px
    rms = float(math.sqrt(float(np.mean(residual[inliers] ** 2)))) if np.any(inliers) else float('inf')
    return (model, inliers, rms)


def rect_detect_outer_dark_ring_center(gray: np.ndarray, config: dict[str, Any]) -> dict[str, Any]:
    """Fit the specified outer black ring from radial edge observations.

    The legacy threshold-run selector can mistake a ray that remains dark up to
    ``search_radius_max_px`` for a real outer edge.  The outward-gradient mode
    instead requires an actual dark-to-light transition, so the search-window
    boundary can no longer pull the fitted circle away from the physical ring.
    """
    cfg = config['outer_dark_ring_center']
    if not bool(cfg.get('enabled', True)):
        raise RectCenterDebugError('OUTER_RING_CENTER_DISABLED')
    h, w = gray.shape[:2]
    blur_ksize = rect__fit_kernel_to_image(int(cfg.get('blur_ksize', 1)), gray.shape, 1)
    blur = cv.GaussianBlur(gray, (blur_ksize, blur_ksize), 0) if blur_ksize > 1 else gray.copy()
    mode = str(cfg.get('search_center_mode', 'image_center_offset')).lower()
    if mode != 'image_center_offset':
        raise RectCenterDebugError(f'OUTER_RING_SEARCH_CENTER_MODE_UNSUPPORTED: {mode}')
    search_center = np.array([
        w * 0.5 + float(cfg.get('search_center_offset_x', 0.0)),
        h * 0.5 + float(cfg.get('search_center_offset_y', 0.0)),
    ], dtype=np.float64)
    r_min = float(cfg['search_radius_min_px'])
    r_max = float(cfg['search_radius_max_px'])
    expected = float(cfg['expected_radius_px'])
    radius_min = float(cfg['radius_min_px'])
    radius_max = float(cfg['radius_max_px'])
    max_center_offset = float(cfg['max_center_offset_from_search_px'])
    run_max = max(1, int(cfg['max_dark_run_width_px']))
    if r_min <= 0.0 or r_max <= r_min or not r_min <= expected <= r_max:
        raise RectCenterDebugError('OUTER_RING_SEARCH_RADIUS_CONFIG_INVALID')
    if str(cfg.get('gray_threshold_mode', 'fixed')).lower() != 'fixed':
        raise RectCenterDebugError('OUTER_RING_ONLY_FIXED_GRAY_THRESHOLD_IS_SUPPORTED')
    threshold = float(cfg['gray_threshold_value'])
    ray_count = max(3, int(cfg['sample_ray_count']))
    run_min = max(1, int(cfg['min_dark_run_width_px']))
    run_max = max(run_min, run_max)
    run_edge = str(cfg.get('dark_run_edge', 'outer')).lower()
    if run_edge not in ('inner', 'midpoint', 'outer'):
        raise RectCenterDebugError(f'OUTER_RING_DARK_RUN_EDGE_INVALID: {run_edge}')
    radii = np.arange(int(math.ceil(r_min)), int(math.floor(r_max)) + 1, dtype=np.float64)
    if radii.size == 0:
        raise RectCenterDebugError('OUTER_RING_SEARCH_RADII_EMPTY')

    raw_mask = (blur <= threshold).astype(np.uint8) * 255
    edge_selection_mode = str(cfg.get('edge_selection_mode', 'threshold_run')).lower()
    if edge_selection_mode not in ('threshold_run', 'outward_gradient'):
        raise RectCenterDebugError(f'OUTER_RING_EDGE_SELECTION_MODE_INVALID: {edge_selection_mode}')
    gradient_half_width = max(1, int(cfg.get('edge_gradient_half_width_px', 6)))
    min_edge_contrast = float(cfg.get('min_outward_edge_contrast', 20.0))
    expected_radius_penalty = max(0.0, float(cfg.get('expected_radius_penalty', 1.0)))
    selected_points: list[tuple[float, float]] = []
    for angle in np.linspace(0.0, 2.0 * math.pi, ray_count, endpoint=False):
        xs = np.rint(search_center[0] + radii * math.cos(angle)).astype(np.int32)
        ys = np.rint(search_center[1] + radii * math.sin(angle)).astype(np.int32)
        valid = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
        values = np.zeros(radii.shape, dtype=np.float64)
        values[valid] = blur[ys[valid], xs[valid]].astype(np.float64)
        if edge_selection_mode == 'outward_gradient':
            contrast = np.full(radii.shape, -np.inf, dtype=np.float64)
            if radii.size > 2 * gradient_half_width:
                contrast[gradient_half_width:-gradient_half_width] = (
                    values[2 * gradient_half_width:] - values[:-2 * gradient_half_width]
                )
            score = contrast - expected_radius_penalty * np.abs(radii - expected)
            chosen_index = int(np.argmax(score))
            if not valid[chosen_index] or contrast[chosen_index] < min_edge_contrast:
                continue
            chosen_radius = float(radii[chosen_index])
        else:
            dark = np.zeros(radii.shape, dtype=bool)
            dark[valid] = values[valid] <= threshold
            padded = np.concatenate(([False], dark, [False]))
            starts = np.flatnonzero(np.diff(padded.astype(np.int8)) == 1)
            ends = np.flatnonzero(np.diff(padded.astype(np.int8)) == -1)
            candidates = [(start, end) for start, end in zip(starts, ends) if run_min <= end - start <= run_max]
            if not candidates:
                continue
            start, end = min(candidates, key=lambda item: abs(float(np.mean(radii[item[0]:item[1]])) - expected))
            if run_edge == 'inner':
                chosen_radius = float(radii[start])
            elif run_edge == 'outer':
                chosen_radius = float(radii[end - 1])
            else:
                chosen_radius = float(np.mean(radii[start:end]))
        selected_points.append((search_center[0] + chosen_radius * math.cos(angle), search_center[1] + chosen_radius * math.sin(angle)))

    points = np.asarray(selected_points, dtype=np.float64)
    threshold_points = cv.cvtColor(blur, cv.COLOR_GRAY2BGR)
    for point in points:
        cv.circle(threshold_points, tuple(np.rint(point).astype(int)), 1, (0, 255, 0), -1)
    base_info = {
        '_outer_center_crop_gray': blur,
        '_outer_center_threshold_raw': raw_mask,
        '_outer_center_threshold_points': threshold_points,
        '_outer_center_diag': {
            'search_center': search_center.tolist(),
            'threshold': threshold,
            'ray_count': ray_count,
            'raw_point_count': int(len(points)),
            'expected_radius_px': expected,
            'search_radius_min_px': r_min,
            'search_radius_max_px': r_max,
            'search_center_mode': mode,
            'edge_selection_mode': edge_selection_mode,
            'edge_gradient_half_width_px': gradient_half_width,
            'min_outward_edge_contrast': min_edge_contrast,
            'expected_radius_penalty': expected_radius_penalty,
        },
    }
    try:
        model, inlier_mask, rms = rect__ransac_circle(
            points, radius_min, radius_max,
            float(cfg['outlier_reject_px']),
        )
    except Exception as exc:
        raise RectCenterDebugError(f'OUTER_RING_FIT_FAILED: {exc}', base_info) from exc
    coverage = float(np.count_nonzero(inlier_mask) / max(len(points), 1))
    offset = float(math.hypot(model[0] - search_center[0], model[1] - search_center[1]))
    checks = (
        (len(points) >= int(cfg['min_inlier_points']), 'OUTER_RING_RAW_POINTS_TOO_FEW'),
        (np.count_nonzero(inlier_mask) >= int(cfg['min_inlier_points']), 'OUTER_RING_INLIERS_TOO_FEW'),
        (coverage >= float(cfg['min_threshold_coverage']), 'OUTER_RING_COVERAGE_TOO_LOW'),
        (rms <= float(cfg['max_fit_rms_px']), 'OUTER_RING_FIT_RMS_TOO_HIGH'),
        (radius_min <= model[2] <= radius_max, 'OUTER_RING_RADIUS_OUT_OF_RANGE'),
        (offset <= max_center_offset, 'OUTER_RING_CENTER_OFFSET_TOO_LARGE'),
    )
    fit_image = threshold_points.copy()
    for point in points[~inlier_mask]:
        cv.circle(fit_image, tuple(np.rint(point).astype(int)), 2, (0, 0, 255), -1)
    cv.circle(fit_image, tuple(np.rint(search_center).astype(int)), 8, (255, 0, 255), 2)
    cv.circle(fit_image, (int(round(model[0])), int(round(model[1]))), int(round(model[2])), (0, 255, 255), 2)
    base_info.update({
        '_outer_center_fit': fit_image,
        '_outer_center_diag': {**base_info['_outer_center_diag'], 'inlier_point_count': int(np.count_nonzero(inlier_mask)), 'coverage': coverage, 'fit_rms_px': rms},
    })
    for valid, message in checks:
        if not valid:
            raise RectCenterDebugError(message, base_info)
    confidence = float(np.clip(0.5 * coverage + 0.5 * (1.0 - rms / max(float(cfg['max_fit_rms_px']), 1e-6)), 0.0, 1.0))
    return {
        'center_x': float(model[0]), 'center_y': float(model[1]), 'center_radius': float(model[2]),
        'feature_scale_radius': float(model[2]), 'center_confidence': confidence,
        'center_method': f'outer_dark_ring_{edge_selection_mode}_{mode}',
        'outer_ring_search_center_x': float(search_center[0]), 'outer_ring_search_center_y': float(search_center[1]),
        'outer_ring_search_radius_min_px': float(r_min),
        'outer_ring_search_radius_max_px': float(r_max),
        'outer_ring_center_x': float(model[0]), 'outer_ring_center_y': float(model[1]),
        'outer_ring_radius_px': float(model[2]), 'outer_ring_threshold_mode': 'fixed',
        'outer_ring_threshold_used': threshold, 'outer_ring_threshold_coverage': coverage,
        'outer_ring_edge_selection_mode': edge_selection_mode,
        'outer_ring_edge_gradient_half_width_px': gradient_half_width,
        'outer_ring_min_outward_edge_contrast': min_edge_contrast,
        'outer_ring_expected_radius_penalty': expected_radius_penalty,
        'outer_ring_raw_point_count': int(len(points)), 'outer_ring_inlier_point_count': int(np.count_nonzero(inlier_mask)),
        'outer_ring_fit_rms_px': rms, 'outer_ring_center_offset_from_search_px': offset,
        'final_center_x': float(model[0]), 'final_center_y': float(model[1]), 'final_center_radius_px': float(model[2]),
        **base_info,
    }


def rect__resolve_feature_ring_radii(shape: tuple[int, ...], center_info: dict[str, Any], config: dict[str, Any]) -> tuple[float, float]:
    cfg = config['feature_ring']
    scale_radius = float(center_info.get('feature_scale_radius', center_info['center_radius']))
    min_dim = float(min(int(shape[0]), int(shape[1])))
    inner = rect__optional_float(cfg.get('r_feature_inner'))
    outer = rect__optional_float(cfg.get('r_feature_outer'))
    if inner is None:
        inner = scale_radius * float(cfg['inner_radius_to_center_radius'])
    if outer is None:
        outer = scale_radius * float(cfg['outer_radius_to_center_radius'])
    inner = max(inner, min_dim * float(cfg['min_inner_ratio_of_image']))
    outer = min(outer, min_dim * float(cfg['max_outer_ratio_of_image']))
    if outer <= inner:
        raise ValueError(f'环形 ROI 半径错误：inner={inner:.1f}, outer={outer:.1f}')
    return (float(inner), float(outer))

def rect_build_annulus_mask(shape: tuple[int, ...], center: tuple[float, float], r_inner: float, r_outer: float) -> np.ndarray:
    h, w = (int(shape[0]), int(shape[1]))
    yy, xx = np.ogrid[:h, :w]
    distance2 = (xx.astype(np.float32) - float(center[0])) ** 2 + (yy.astype(np.float32) - float(center[1])) ** 2
    return ((distance2 >= r_inner ** 2) & (distance2 <= r_outer ** 2)).astype(np.uint8) * 255

def rect_extract_annulus_roi(image: np.ndarray, gray: np.ndarray, ring_mask: np.ndarray) -> dict[str, Any]:
    points = cv.findNonZero(ring_mask)
    if points is None:
        raise RuntimeError('ANNULUS_MASK_EMPTY')
    x, y, w, h = cv.boundingRect(points)
    return {'image_roi': image[y:y + h, x:x + w], 'gray_roi': gray[y:y + h, x:x + w], 'mask_roi': ring_mask[y:y + h, x:x + w], 'offset': (int(x), int(y)), 'bbox': (int(x), int(y), int(w), int(h))}

def rect_enhance_annulus_roi(gray_roi: np.ndarray, mask_roi: np.ndarray, config: dict[str, Any]) -> dict[str, np.ndarray | float]:
    """完整环带响应：高斯平滑 → Scharr → 背景差分 → 融合；不使用 CLAHE。"""
    cfg = config['local_enhance']
    blur_ksize = rect__fit_kernel_to_image(int(cfg['blur_ksize']), gray_roi.shape, 1)
    smooth = cv.GaussianBlur(gray_roi, (blur_ksize, blur_ksize), 0) if blur_ksize > 1 else gray_roi.copy()
    grad_x = cv.Scharr(smooth, cv.CV_32F, 1, 0)
    grad_y = cv.Scharr(smooth, cv.CV_32F, 0, 1)
    edge_mag = cv.magnitude(grad_x, grad_y)
    edge_norm = rect__robust_normalize(edge_mag, mask_roi)
    background_ksize = rect__fit_kernel_to_image(int(cfg['background_blur_ksize']), gray_roi.shape, 3)
    background = cv.GaussianBlur(smooth, (background_ksize, background_ksize), 0)
    contrast = cv.absdiff(smooth, background)
    contrast_norm = rect__robust_normalize(contrast.astype(np.float32), mask_roi)
    edge_weight = max(0.0, float(cfg['response_edge_weight']))
    contrast_weight = max(0.0, float(cfg['response_contrast_weight']))
    weight_sum = edge_weight + contrast_weight
    if weight_sum <= 1e-09:
        raise ValueError('response_edge_weight 和 response_contrast_weight 不能同时为 0')
    response = (edge_weight * edge_norm + contrast_weight * contrast_norm) / weight_sum
    response = response.astype(np.float32)
    response[mask_roi == 0] = 0.0
    values = response[mask_roi > 0]
    if values.size == 0:
        raise RuntimeError('ANNULUS_RESPONSE_EMPTY')
    percentile = float(np.clip(float(cfg['response_percentile']), 0.0, 100.0))
    response_threshold = float(np.percentile(values, percentile))
    response_mask = ((response >= response_threshold) & (mask_roi > 0)).astype(np.uint8) * 255
    morph_kernel = rect__make_odd(int(cfg['morph_kernel']), 1)
    close_iterations = max(0, int(cfg['morph_close_iterations']))
    open_iterations = max(0, int(cfg['morph_open_iterations']))
    if morph_kernel > 1:
        kernel_close = cv.getStructuringElement(cv.MORPH_RECT, (morph_kernel, morph_kernel))
        if close_iterations > 0:
            response_mask = cv.morphologyEx(response_mask, cv.MORPH_CLOSE, kernel_close, iterations=close_iterations)
        if open_iterations > 0:
            kernel_open = cv.getStructuringElement(cv.MORPH_ELLIPSE, (morph_kernel, morph_kernel))
            response_mask = cv.morphologyEx(response_mask, cv.MORPH_OPEN, kernel_open, iterations=open_iterations)
    response_mask = cv.bitwise_and(response_mask, mask_roi)
    return {'smooth': smooth, 'edge_mag': edge_mag, 'edge_norm': edge_norm, 'background': background, 'contrast': contrast, 'contrast_norm': contrast_norm, 'response': response, 'response_mask': response_mask, 'response_threshold': response_threshold}

def rect__resolve_area_limits(center_info: dict[str, Any], config: dict[str, Any]) -> tuple[float, float]:
    cfg = config['rect_feature']
    scale_radius = float(center_info.get('feature_scale_radius', center_info['center_radius']))
    min_area = rect__optional_float(cfg.get('min_area'))
    max_area = rect__optional_float(cfg.get('max_area'))
    if min_area is None:
        min_area = scale_radius ** 2 * float(cfg['min_area_center_radius_ratio'])
    if max_area is None:
        max_area = scale_radius ** 2 * float(cfg['max_area_center_radius_ratio'])
    return (float(min_area), float(max_area))

def rect__green_reflection_ratio(crop: np.ndarray, threshold: float) -> float:
    if crop.ndim != 3 or crop.shape[2] < 3 or crop.size == 0:
        return 0.0
    b = crop[:, :, 0].astype(np.float32)
    g = crop[:, :, 1].astype(np.float32)
    r = crop[:, :, 2].astype(np.float32)
    return float(np.mean(g - (r + b) * 0.5 >= threshold))


def rect__bright_patch_metrics(
    smooth: np.ndarray,
    mask_roi: np.ndarray,
    rect: tuple[tuple[float, float], tuple[float, float], float],
) -> dict[str, float]:
    """测量矩形内部亮斑相对周边环带的对比度和完整性。

    该指标只描述候选自身的图像证据，不依赖角度、固定位置或历史样本。
    使用内部 P10 对周边 P50，避免少量高光把错误候选抬高。
    """
    box = cv.boxPoints(rect).astype(np.float32)
    center = box.mean(axis=0)
    inner_box = center + (box - center) * 0.70
    full_box = center + (box - center) * 0.98
    outer_box = center + (box - center) * 1.45

    def polygon_mask(points: np.ndarray) -> np.ndarray:
        output = np.zeros(mask_roi.shape[:2], dtype=np.uint8)
        cv.fillConvexPoly(output, np.rint(points).astype(np.int32), 255)
        return output > 0

    inner = polygon_mask(inner_box) & (mask_roi > 0)
    full = polygon_mask(full_box) & (mask_roi > 0)
    outer = polygon_mask(outer_box) & (mask_roi > 0)
    surround = outer & ~full
    inner_values = smooth[inner].astype(np.float32)
    surround_values = smooth[surround].astype(np.float32)
    if inner_values.size == 0 or surround_values.size == 0:
        return {
            'bright_inner_contrast': 0.0,
            'bright_inner_coverage': 0.0,
            'bright_inner_std': 999.0,
        }
    surround_p50 = float(np.percentile(surround_values, 50.0))
    inner_p10 = float(np.percentile(inner_values, 10.0))
    return {
        'bright_inner_contrast': float(inner_p10 - surround_p50),
        'bright_inner_coverage': float(np.mean(inner_values >= surround_p50 + 40.0)),
        'bright_inner_std': float(np.std(inner_values)),
    }


def rect__rectangle_side_support(
    edge_mag: np.ndarray,
    mask_roi: np.ndarray,
    rect: tuple[tuple[float, float], tuple[float, float], float],
) -> dict[str, float]:
    """计算旋转矩形四条边的边缘支撑，重点看最弱的一边。"""
    box = cv.boxPoints(rect).astype(np.float32)
    valid_edge = edge_mag[mask_roi > 0]
    reference = float(np.percentile(valid_edge, 85.0)) if valid_edge.size else 1.0
    reference = max(reference, 1.0)
    side_values: list[float] = []
    for index in range(4):
        start = box[index]
        end = box[(index + 1) % 4]
        length = float(np.linalg.norm(end - start))
        sample_count = max(12, int(round(length / 3.0)))
        fraction = np.linspace(0.12, 0.88, sample_count, dtype=np.float32)
        points = start[None, :] * (1.0 - fraction[:, None]) + end[None, :] * fraction[:, None]
        xs = np.clip(np.rint(points[:, 0]).astype(np.int32), 0, edge_mag.shape[1] - 1)
        ys = np.clip(np.rint(points[:, 1]).astype(np.int32), 0, edge_mag.shape[0] - 1)
        side_values.append(float(np.percentile(edge_mag[ys, xs], 75.0)) / reference)
    return {
        'rectangle_side_support_min': float(np.clip(min(side_values), 0.0, 2.0)),
        'rectangle_side_support_mean': float(np.clip(sum(side_values) / len(side_values), 0.0, 2.0)),
    }

def rect_compute_angle_from_vertical(cx: float, cy: float, hx: float, hy: float) -> tuple[float, float]:
    dx, dy = (float(hx) - float(cx), float(hy) - float(cy))
    angle = math.degrees(math.atan2(dx, -dy))
    return (rect_normalize_angle_signed(angle), rect_normalize_angle_360(angle))

def rect__box_to_bbox(box: np.ndarray) -> tuple[int, int, int, int]:
    x0 = int(math.floor(float(np.min(box[:, 0]))))
    y0 = int(math.floor(float(np.min(box[:, 1]))))
    x1 = int(math.ceil(float(np.max(box[:, 0]))))
    y1 = int(math.ceil(float(np.max(box[:, 1]))))
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))

def rect__bbox_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x0, y0 = (max(ax, bx), max(ay, by))
    x1, y1 = (min(ax + aw, bx + bw), min(ay + ah, by + bh))
    inter = max(0, x1 - x0) * max(0, y1 - y0)
    union = aw * ah + bw * bh - inter
    return float(inter / union) if union > 0 else 0.0

def rect__candidate_metrics(contour: np.ndarray, rect: tuple[tuple[float, float], tuple[float, float], float], annulus: dict[str, Any], enhanced: dict[str, Any], image: np.ndarray, center_info: dict[str, Any], ring_radii: tuple[float, float], config: dict[str, Any]) -> dict[str, float | tuple[float, float] | np.ndarray]:
    (rx, ry), (rw, rh), rect_angle = rect
    offset_x, offset_y = annulus['offset']
    hole_center = (float(rx + offset_x), float(ry + offset_y))
    local_mask = np.zeros(annulus['mask_roi'].shape[:2], dtype=np.uint8)
    cv.drawContours(local_mask, [contour], -1, 255, -1)
    local_mask = cv.dilate(local_mask, cv.getStructuringElement(cv.MORPH_ELLIPSE, (5, 5)), iterations=1)
    local_mask = cv.bitwise_and(local_mask, annulus['mask_roi'])
    valid = local_mask > 0
    edge_values = enhanced['edge_mag'][valid]
    gray_values = enhanced['smooth'][valid]
    edge_strength = float(np.percentile(edge_values, 85.0)) if edge_values.size else 0.0
    local_contrast = float(np.percentile(gray_values, 90.0) - np.percentile(gray_values, 10.0)) if gray_values.size else 0.0
    area = float(cv.contourArea(contour))
    long_side = max(float(rw), float(rh))
    short_side = max(min(float(rw), float(rh)), 1e-06)
    aspect = long_side / short_side
    fill_ratio = float(area / max(long_side * short_side, 1.0))
    rect_cfg = config['rect_feature']
    expected_fill_ratio = max(float(rect_cfg['expected_fill_ratio']), 1e-06)
    fill_ratio_tolerance = max(
        float(rect_cfg.get('fill_ratio_tolerance', expected_fill_ratio)),
        1e-06,
    )
    # A contour that is too full usually covers a reflection or a merged edge,
    # so fill quality must fall on both sides of the expected rectangle fill.
    fill_score = float(
        np.clip(
            1.0 - abs(fill_ratio - expected_fill_ratio) / fill_ratio_tolerance,
            0.0,
            1.0,
        )
    )
    expected_aspect = max(float(rect_cfg['expected_aspect_ratio']), 1e-06)
    aspect_tolerance = max(float(rect_cfg['aspect_ratio_tolerance']), 1e-06)
    aspect_score = max(0.0, 1.0 - abs(aspect - expected_aspect) / aspect_tolerance)
    rectangle_completeness = float(np.clip(0.6 * fill_score + 0.4 * aspect_score, 0.0, 1.0))
    cx, cy = (float(center_info['center_x']), float(center_info['center_y']))
    hx, hy = hole_center
    hole_radius = float(math.hypot(hx - cx, hy - cy))
    signed_angle, angle_360 = rect_compute_angle_from_vertical(cx, cy, hx, hy)
    long_axis_angle = float(rect_angle) if float(rw) >= float(rh) else float(rect_angle) + 90.0
    radial_angle = math.degrees(math.atan2(hy - cy, hx - cx))
    axial_delta = abs(((long_axis_angle - radial_angle + 90.0) % 180.0) - 90.0)
    tangent_error = abs(90.0 - axial_delta)
    tangent_tolerance = max(
        float(rect_cfg.get('tangent_alignment_tolerance_deg', 12.0)),
        0.1,
    )
    tangent_alignment = float(
        np.clip(1.0 - tangent_error / tangent_tolerance, 0.0, 1.0)
    )
    ring_inner, ring_outer = ring_radii
    ring_mid = 0.5 * (ring_inner + ring_outer)
    ring_half_width = max(0.5 * (ring_outer - ring_inner), 1.0)
    radius_consistency = 1.0 - min(abs(hole_radius - ring_mid) / ring_half_width, 1.0)
    ys, xs = np.nonzero(valid)
    if xs.size:
        x0 = max(0, int(xs.min() + offset_x))
        y0 = max(0, int(ys.min() + offset_y))
        x1 = min(image.shape[1], int(xs.max() + offset_x + 1))
        y1 = min(image.shape[0], int(ys.max() + offset_y + 1))
        crop = image[y0:y1, x0:x1]
    else:
        crop = np.empty((0, 0, 3), dtype=np.uint8)
    crop_gray = cv.cvtColor(crop, cv.COLOR_BGR2GRAY) if crop.size else np.empty((0, 0), np.uint8)
    score_cfg = config['score']
    saturated_ratio = float(np.mean(crop_gray >= int(score_cfg['saturation_gray_thresh']))) if crop_gray.size else 0.0
    green_ratio = rect__green_reflection_ratio(crop, float(score_cfg['green_excess_thresh'])) if crop.size else 0.0
    bright_metrics = rect__bright_patch_metrics(enhanced['smooth'], annulus['mask_roi'], rect)
    side_metrics = rect__rectangle_side_support(enhanced['edge_mag'], annulus['mask_roi'], rect)
    box_local = cv.boxPoints(rect).astype(np.float32)
    box_global = box_local.copy()
    box_global[:, 0] += float(offset_x)
    box_global[:, 1] += float(offset_y)
    return {'hole_center': hole_center, 'hole_radius': hole_radius, 'hole_angle_cw_from_vertical_signed_deg': signed_angle, 'hole_angle_cw_from_vertical_360_deg': angle_360, 'edge_strength': edge_strength, 'local_contrast': local_contrast, 'fill_ratio': fill_ratio, 'rectangle_completeness': rectangle_completeness, 'radius_consistency': float(radius_consistency), 'tangent_alignment': tangent_alignment, 'tangent_error_deg': float(tangent_error), 'long_axis_angle_deg': float(long_axis_angle), 'saturated_ratio': saturated_ratio, 'green_reflection_ratio': green_ratio, 'long_side_px': long_side, 'short_side_px': short_side, 'aspect_ratio': aspect, 'rect_angle_deg': float(rect_angle), 'box_global': box_global, **bright_metrics, **side_metrics}

def rect_score_candidate(metrics: dict[str, Any], config: dict[str, Any]) -> tuple[float, str]:
    score_cfg = config['score']
    rect_cfg = config['rect_feature']
    min_edge = max(float(rect_cfg['min_edge_strength']), 1e-06)
    min_contrast = max(float(rect_cfg['min_local_contrast']), 1e-06)
    edge_component = float(np.clip(float(metrics['edge_strength']) / (min_edge * 5.0), 0.0, 1.0))
    contrast_component = float(np.clip(float(metrics['local_contrast']) / (min_contrast * 5.0), 0.0, 1.0))
    rect_component = float(np.clip(float(metrics['rectangle_completeness']), 0.0, 1.0))
    radius_component = float(np.clip(float(metrics['radius_consistency']), 0.0, 1.0))
    weights = {'edge': max(0.0, float(score_cfg['w_edge'])), 'contrast': max(0.0, float(score_cfg['w_contrast'])), 'rect': max(0.0, float(score_cfg['w_rect'])), 'radius': max(0.0, float(score_cfg['w_radius'])), 'tangent': max(0.0, float(score_cfg.get('w_tangent_alignment', 0.8)))}
    total = sum(weights.values()) or 1.0
    tangent_component = float(np.clip(float(metrics.get('tangent_alignment', 1.0)), 0.0, 1.0))
    positive = (weights['edge'] * edge_component + weights['contrast'] * contrast_component + weights['rect'] * rect_component + weights['radius'] * radius_component + weights['tangent'] * tangent_component) / total
    low_contrast_penalty = 1.0 if float(metrics['local_contrast']) < min_contrast else 0.0
    penalty = (float(score_cfg['w_low_contrast']) * low_contrast_penalty + float(score_cfg['w_green']) * float(metrics['green_reflection_ratio']) + float(score_cfg['w_saturation']) * float(metrics['saturated_ratio'])) / (total + 1.0)
    score = float(np.clip(positive - penalty, 0.0, 1.0))
    reason = f"edge={edge_component:.2f}, contrast={contrast_component:.2f}, rect={rect_component:.2f}, radius={radius_component:.2f}, tangent={tangent_component:.2f}, green={float(metrics['green_reflection_ratio']):.2f}, sat={float(metrics['saturated_ratio']):.2f}"
    return (score, reason)

def rect__candidate_from_contour(contour: np.ndarray, annulus: dict[str, Any], enhanced: dict[str, Any], image: np.ndarray, center_info: dict[str, Any], ring_radii: tuple[float, float], config: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    area = float(cv.contourArea(contour))
    min_area, max_area = rect__resolve_area_limits(center_info, config)
    if area < min_area:
        return (None, 'area_too_small')
    if area > max_area:
        return (None, 'area_too_large')
    rect = cv.minAreaRect(contour)
    (_, _), (rw, rh), _ = rect
    if rw < 1.0 or rh < 1.0:
        return (None, 'invalid_rect')
    long_side = max(float(rw), float(rh))
    short_side = max(min(float(rw), float(rh)), 1e-06)
    aspect = long_side / short_side
    cfg = config['rect_feature']
    if aspect < float(cfg['min_aspect_ratio']):
        return (None, 'aspect_too_small')
    if aspect > float(cfg['max_aspect_ratio']):
        return (None, 'aspect_too_large')
    min_long = rect__optional_float(cfg.get('min_long_side_px'))
    max_long = rect__optional_float(cfg.get('max_long_side_px'))
    min_short = rect__optional_float(cfg.get('min_short_side_px'))
    max_short = rect__optional_float(cfg.get('max_short_side_px'))
    if min_long is not None and long_side < min_long:
        return (None, 'long_side_too_small')
    if max_long is not None and long_side > max_long:
        return (None, 'long_side_too_large')
    if min_short is not None and short_side < min_short:
        return (None, 'short_side_too_small')
    if max_short is not None and short_side > max_short:
        return (None, 'short_side_too_large')
    metrics = rect__candidate_metrics(contour, rect, annulus, enhanced, image, center_info, ring_radii, config)
    max_candidate_tangent_error = rect__optional_float(
        cfg.get('max_tangent_error_deg_for_candidate')
    )
    if (
        max_candidate_tangent_error is not None
        and float(metrics['tangent_error_deg']) > max_candidate_tangent_error
    ):
        return (None, 'tangent_error_too_large')
    min_radius_consistency = config['rect_feature'].get('min_radius_consistency')
    if min_radius_consistency is not None and float(metrics['radius_consistency']) < float(min_radius_consistency):
        return (None, 'radius_consistency_too_low')
    if float(metrics['fill_ratio']) < float(cfg['min_fill_ratio']):
        return (None, 'fill_ratio_too_low')
    if bool(cfg['reject_touching_ring_boundary']):
        offset_x, offset_y = annulus['offset']
        global_points = contour.reshape(-1, 2).astype(np.float32)
        global_points[:, 0] += float(offset_x)
        global_points[:, 1] += float(offset_y)
        cx, cy = (float(center_info['center_x']), float(center_info['center_y']))
        radii = np.hypot(global_points[:, 0] - cx, global_points[:, 1] - cy)
        margin = float(cfg['ring_boundary_margin_px'])
        if float(np.min(radii)) <= ring_radii[0] + margin:
            return (None, 'touch_inner_ring_boundary')
        if float(np.max(radii)) >= ring_radii[1] - margin:
            return (None, 'touch_outer_ring_boundary')
    score, reason = rect_score_candidate(metrics, config)
    box = np.asarray(metrics['box_global'], dtype=np.float32)
    candidate = {'ok': True, 'hole_center': metrics['hole_center'], 'hole_radius': float(metrics['hole_radius']), 'hole_angle_cw_from_vertical_signed_deg': float(metrics['hole_angle_cw_from_vertical_signed_deg']), 'hole_angle_cw_from_vertical_360_deg': float(metrics['hole_angle_cw_from_vertical_360_deg']), 'hole_score': score, 'selection_score': score, 'hole_bbox': rect__box_to_bbox(box), 'hole_box': box.tolist(), 'area': area, 'long_side_px': float(metrics['long_side_px']), 'short_side_px': float(metrics['short_side_px']), 'aspect_ratio': float(metrics['aspect_ratio']), 'fill_ratio': float(metrics['fill_ratio']), 'edge_strength': float(metrics['edge_strength']), 'local_contrast': float(metrics['local_contrast']), 'rectangle_completeness': float(metrics['rectangle_completeness']), 'radius_consistency': float(metrics['radius_consistency']), 'tangent_alignment': float(metrics['tangent_alignment']), 'tangent_error_deg': float(metrics['tangent_error_deg']), 'long_axis_angle_deg': float(metrics['long_axis_angle_deg']), 'saturated_ratio': float(metrics['saturated_ratio']), 'green_reflection_ratio': float(metrics['green_reflection_ratio']), 'bright_inner_contrast': float(metrics['bright_inner_contrast']), 'bright_inner_coverage': float(metrics['bright_inner_coverage']), 'bright_inner_std': float(metrics['bright_inner_std']), 'rectangle_side_support_min': float(metrics['rectangle_side_support_min']), 'rectangle_side_support_mean': float(metrics['rectangle_side_support_mean']), 'hole_quality_reason': reason, '_contour': contour + np.array([[[annulus['offset'][0], annulus['offset'][1]]]], dtype=contour.dtype)}
    return (candidate, 'accepted')


def rect__recovered_candidate_score(candidate: dict[str, Any], config: dict[str, Any]) -> tuple[float, str]:
    """给闭运算恢复的候选单独评分，避免断裂边缘被基础分数压掉。"""
    recovery = config.get('fragment_recovery', {})
    bright_low = float(recovery.get('bright_contrast_low', 40.0))
    bright_high = max(bright_low + 1.0, float(recovery.get('bright_contrast_high', 80.0)))
    max_std = max(1.0, float(recovery.get('max_inner_std_for_score', 40.0)))
    bright = float(np.clip((float(candidate.get('bright_inner_contrast', 0.0)) - bright_low) / (bright_high - bright_low), 0.0, 1.0))
    uniform = float(np.clip(1.0 - float(candidate.get('bright_inner_std', 999.0)) / max_std, 0.0, 1.0))
    base = float(np.clip(float(candidate.get('hole_score', 0.0)), 0.0, 1.0))
    tangent = float(np.clip(float(candidate.get('tangent_alignment', 0.0)), 0.0, 1.0))
    radius = float(np.clip(float(candidate.get('radius_consistency', 0.0)), 0.0, 1.0))
    side = float(np.clip(float(candidate.get('rectangle_side_support_min', 0.0)), 0.0, 1.0))
    shape = float(np.clip(float(candidate.get('rectangle_completeness', 0.0)) * 4.0, 0.0, 1.0))
    score = 0.15 * base + 0.20 * bright + 0.10 * uniform + 0.10 * tangent + 0.10 * radius + 0.25 * side + 0.10 * shape
    reason = f"recovered base={base:.2f}, bright={bright:.2f}, uniform={uniform:.2f}, tangent={tangent:.2f}, radius={radius:.2f}, side={side:.2f}, shape={shape:.2f}"
    return (float(np.clip(score, 0.0, 1.0)), reason)


def rect__recovered_candidate_allowed(candidate: dict[str, Any], config: dict[str, Any]) -> bool:
    recovery = config.get('fragment_recovery', {})
    return (
        float(candidate.get('bright_inner_contrast', 0.0)) >= float(recovery.get('min_bright_contrast', 60.0))
        and float(candidate.get('bright_inner_coverage', 0.0)) >= float(recovery.get('min_bright_coverage', 0.95))
        and float(candidate.get('bright_inner_std', 999.0)) <= float(recovery.get('max_inner_std', 25.0))
        and float(candidate.get('fill_ratio', 0.0)) >= float(recovery.get('min_fill_ratio', 0.55))
        and float(candidate.get('tangent_alignment', 0.0)) >= float(recovery.get('min_tangent_alignment', 0.85))
        and float(candidate.get('radius_consistency', 0.0)) >= float(recovery.get('min_radius_consistency', 0.70))
        and float(candidate.get('rectangle_side_support_min', 0.0)) >= float(recovery.get('min_side_support', 0.85))
    )

def rect_nms_candidates(candidates: list[dict[str, Any]], config: dict[str, Any]) -> list[dict[str, Any]]:
    cfg = config['rect_feature']
    center_dist = float(cfg['candidate_nms_center_dist_px'])
    iou_threshold = float(cfg['candidate_nms_iou_threshold'])
    max_count = int(cfg['max_candidates_after_nms'])
    selected: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda item: float(item['hole_score']), reverse=True):
        hx, hy = candidate['hole_center']
        duplicate = False
        for kept in selected:
            kx, ky = kept['hole_center']
            distance = math.hypot(float(hx) - float(kx), float(hy) - float(ky))
            iou = rect__bbox_iou(tuple(candidate['hole_bbox']), tuple(kept['hole_bbox']))
            if distance <= center_dist or iou >= iou_threshold:
                duplicate = True
                break
        if not duplicate:
            selected.append(candidate)
            if len(selected) >= max_count:
                break
    return selected

def rect_apply_periodic_consensus(candidates: list[dict[str, Any]], config: dict[str, Any]) -> dict[str, Any]:
    cfg = config['periodic']
    score_cfg = config['score']
    period = float(cfg['period_deg'])
    tolerance = max(float(cfg['phase_tolerance_deg']), 0.1)
    expected_count = max(1, int(cfg['expected_feature_count']))
    if not candidates:
        return {'ok': False, 'phase_mod_period_deg': None, 'support_count': 0, 'expected_feature_count': expected_count, 'period_deg': period}
    phases = [float(item['hole_angle_cw_from_vertical_360_deg']) % period for item in candidates]
    weights = [max(float(item['hole_score']), 0.01) for item in candidates]
    best_seed = phases[0]
    best_support_score = -1.0
    for seed in phases:
        support_score = 0.0
        for phase, weight in zip(phases, weights):
            distance = rect_periodic_distance_deg(phase, seed, period)
            support_score += weight * max(0.0, 1.0 - distance / tolerance)
        if support_score > best_support_score:
            best_support_score = support_score
            best_seed = seed
    support_indices = [index for index, phase in enumerate(phases) if rect_periodic_distance_deg(phase, best_seed, period) <= tolerance]
    if not support_indices:
        support_indices = [int(np.argmax(weights))]
    sin_sum = 0.0
    cos_sum = 0.0
    for index in support_indices:
        theta = 2.0 * math.pi * phases[index] / period
        weight = weights[index]
        sin_sum += weight * math.sin(theta)
        cos_sum += weight * math.cos(theta)
    phase = math.atan2(sin_sum, cos_sum) * period / (2.0 * math.pi) % period
    assignment_tolerance = max(float(cfg['assignment_tolerance_deg']), tolerance)
    initial_slot_best: dict[int, dict[str, Any]] = {}
    for candidate in candidates:
        angle = float(candidate['hole_angle_cw_from_vertical_360_deg'])
        candidate_phase = angle % period
        phase_delta = rect_periodic_distance_deg(candidate_phase, phase, period)
        if phase_delta > assignment_tolerance:
            continue
        slot_index = int(round((angle - phase) / period)) % expected_count
        previous = initial_slot_best.get(slot_index)
        if previous is None or float(candidate['hole_score']) > float(previous['hole_score']):
            initial_slot_best[slot_index] = candidate
    if initial_slot_best:
        sin_sum = 0.0
        cos_sum = 0.0
        for candidate in initial_slot_best.values():
            candidate_phase = float(candidate['hole_angle_cw_from_vertical_360_deg']) % period
            theta = 2.0 * math.pi * candidate_phase / period
            weight = max(float(candidate['hole_score']), 0.01)
            sin_sum += weight * math.sin(theta)
            cos_sum += weight * math.cos(theta)
        phase = math.atan2(sin_sum, cos_sum) * period / (2.0 * math.pi) % period
    consensus_weight = max(0.0, float(score_cfg['w_period_consensus']))
    slot_best: dict[int, dict[str, Any]] = {}
    for candidate in candidates:
        angle = float(candidate['hole_angle_cw_from_vertical_360_deg'])
        candidate_phase = angle % period
        phase_delta = rect_periodic_distance_deg(candidate_phase, phase, period)
        periodic_score = max(0.0, 1.0 - phase_delta / tolerance)
        candidate['angle_mod_period_deg'] = candidate_phase
        candidate['phase_consensus_delta_deg'] = phase_delta
        candidate['periodic_consistency'] = periodic_score
        candidate['selection_score'] = float(np.clip((float(candidate['hole_score']) + consensus_weight * periodic_score) / (1.0 + consensus_weight), 0.0, 1.0))
        slot_index = int(round((angle - phase) / period)) % expected_count
        candidate['periodic_slot_index'] = slot_index
        candidate['periodic_inlier'] = bool(phase_delta <= assignment_tolerance)
        if candidate['periodic_inlier']:
            previous = slot_best.get(slot_index)
            if previous is None or float(candidate['selection_score']) > float(previous['selection_score']):
                slot_best[slot_index] = candidate
    # When a recovered candidate competes with a primary candidate in the same
    # slot, use the four-side support as a shape-validity tie breaker. This is
    # only active for mixed primary/recovered sets, so historical primary-only
    # selections keep their original ranking.
    recovery_cfg = config.get('fragment_recovery', {})
    if bool(recovery_cfg.get('enabled', True)):
        has_primary = any(item.get('candidate_source') == 'primary' for item in candidates)
        has_recovered = any(item.get('candidate_source') == 'recovered' for item in candidates)
        min_side = float(recovery_cfg.get('min_side_support', 0.85))
        weak_side_upper = float(recovery_cfg.get('weak_side_upper', 0.80))
        weak_shape_upper = float(recovery_cfg.get('weak_shape_upper', 0.50))
        has_weak_primary = any(
            item.get('candidate_source') == 'primary'
            and (
                float(item.get('rectangle_side_support_min', 0.0)) < min_side
                or (
                    float(item.get('rectangle_side_support_min', 0.0)) < weak_side_upper
                    and float(item.get('rectangle_completeness', 0.0)) < weak_shape_upper
                )
            )
            for item in candidates
        )
        if has_primary and has_recovered and has_weak_primary:
            bonus = float(recovery_cfg.get('mixed_side_bonus', 0.15))
            penalty = float(recovery_cfg.get('mixed_weak_side_penalty', 0.15))
            for candidate in candidates:
                side = float(np.clip(float(candidate.get('rectangle_side_support_min', 0.0)), 0.0, 1.0))
                if candidate.get('candidate_source') == 'recovered':
                    candidate['selection_score'] = float(np.clip(float(candidate['selection_score']) + bonus * side, 0.0, 1.0))
                elif side < min_side:
                    candidate['selection_score'] = float(np.clip(float(candidate['selection_score']) - penalty * (min_side - side) / max(min_side, 1e-6), 0.0, 1.0))
            slot_best = {}
            for candidate in candidates:
                if not candidate.get('periodic_inlier'):
                    continue
                slot_index = int(candidate['periodic_slot_index'])
                previous = slot_best.get(slot_index)
                if previous is None or float(candidate['selection_score']) > float(previous['selection_score']):
                    slot_best[slot_index] = candidate
    inlier_candidates = sorted(slot_best.values(), key=lambda item: float(item['selection_score']), reverse=True)
    return {'ok': True, 'phase_mod_period_deg': float(phase), 'period_deg': period, 'support_count': len(support_indices), 'unique_slot_count': len(slot_best), 'expected_feature_count': expected_count, 'support_score': float(best_support_score), 'inlier_candidates': inlier_candidates}


def rect_rank_final_candidates(
    candidates: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rank final candidates after enforcing tangential rectangle geometry."""
    max_error = float(
        config['score'].get('max_tangent_error_deg_for_final_selection', float('inf'))
    )
    qualified = [
        item for item in candidates
        if float(item.get('tangent_error_deg', float('inf'))) <= max_error
    ]
    # Never re-admit candidates that failed the configured tangent gate.
    # Falling back to all candidates can select a visibly non-tangential
    # rectangle when every detected contour is geometrically invalid.
    selection_pool = qualified
    if bool(config['score'].get('phase_alignment_priority', True)):
        ranked = sorted(
            selection_pool,
            key=lambda item: (
                float(item.get('phase_consensus_delta_deg', float('inf'))),
                -float(item['hole_score']),
            ),
        )
    else:
        ranked = sorted(selection_pool, key=lambda item: float(item['hole_score']), reverse=True)
    return ranked, {
        'max_tangent_error_deg': max_error,
        'qualified_count': len(qualified),
        'fallback': False,
        'phase_alignment_priority': bool(config['score'].get('phase_alignment_priority', True)),
    }


def rect__resolve_contour_retrieval_mode(config: dict[str, Any]) -> tuple[str, int]:
    """读取 config2 的轮廓层级模式。

    external: 仅最外层轮廓；容易漏掉白色矩形框内部的黑色孔洞轮廓。
    list:     返回全部轮廓但不建立层级；适合本项目的矩形边框响应。
    tree:     返回全部轮廓并建立完整层级。
    ccomp:    返回两级轮廓层级。
    """
    raw_mode = str(
        config.get('rect_feature', {}).get('contour_retrieval_mode', 'list')
    ).strip().lower()
    mapping = {
        'external': cv.RETR_EXTERNAL,
        'list': cv.RETR_LIST,
        'tree': cv.RETR_TREE,
        'ccomp': cv.RETR_CCOMP,
    }
    if raw_mode not in mapping:
        allowed = ' / '.join(mapping)
        raise ValueError(
            f"rect_feature.contour_retrieval_mode 只允许 {allowed}，当前={raw_mode!r}"
        )
    return raw_mode, mapping[raw_mode]


def rect__detect_rect_features_in_annulus_once(image: np.ndarray, gray: np.ndarray, center_info: dict[str, Any], ring_mask: np.ndarray, ring_radii: tuple[float, float], config: dict[str, Any]) -> dict[str, Any]:
    annulus = rect_extract_annulus_roi(image, gray, ring_mask)
    enhanced = rect_enhance_annulus_roi(annulus['gray_roi'], annulus['mask_roi'], config)
    retrieval_name, retrieval_mode = rect__resolve_contour_retrieval_mode(config)
    recovery_cfg = config.get('fragment_recovery', {})
    reject_stats: dict[str, int] = {}
    accepted_primary: list[dict[str, Any]] = []
    accepted_recovered: list[dict[str, Any]] = []

    def collect(mask: np.ndarray, target: list[dict[str, Any]], source: str) -> int:
        contours, _ = cv.findContours(mask, retrieval_mode, cv.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            candidate, reason = rect__candidate_from_contour(contour, annulus, enhanced, image, center_info, ring_radii, config)
            if candidate is None:
                key = f'{source}_{reason}' if source != 'primary' else reason
                reject_stats[key] = reject_stats.get(key, 0) + 1
                continue
            candidate['candidate_source'] = source
            if source == 'recovered':
                if not rect__recovered_candidate_allowed(candidate, config):
                    reject_stats['recovered_bright_quality_too_low'] = reject_stats.get('recovered_bright_quality_too_low', 0) + 1
                    continue
                recovered_score, recovered_reason = rect__recovered_candidate_score(candidate, config)
                candidate['hole_score'] = recovered_score
                candidate['selection_score'] = recovered_score
                candidate['hole_quality_reason'] = recovered_reason
                target.append(candidate)
            else:
                target.append(candidate)
        return len(contours)

    primary_contour_count = collect(enhanced['response_mask'], accepted_primary, 'primary')
    recovered_contour_count = 0
    if bool(recovery_cfg.get('enabled', True)):
        kernel_size = rect__make_odd(int(recovery_cfg.get('morph_kernel', 5)), 3)
        close_iterations = max(1, int(recovery_cfg.get('close_iterations', 2)))
        kernel = cv.getStructuringElement(cv.MORPH_RECT, (kernel_size, kernel_size))
        recovered_mask = cv.morphologyEx(enhanced['response_mask'], cv.MORPH_CLOSE, kernel, iterations=close_iterations)
        recovered_mask = cv.bitwise_and(recovered_mask, annulus['mask_roi'])
        recovered_contour_count = collect(recovered_mask, accepted_recovered, 'recovered')

    primary_nms = rect_nms_candidates(accepted_primary, config)
    recovered_nms = rect_nms_candidates(accepted_recovered, config)
    primary_periodic = rect_apply_periodic_consensus(primary_nms, config)
    primary_inliers = primary_periodic.get('inlier_candidates', []) if primary_periodic.get('ok') else []
    primary_output = primary_inliers if primary_inliers else primary_nms
    primary_ranked = sorted(primary_output, key=lambda item: float(item['hole_score']), reverse=True)
    primary_best = primary_ranked[0] if primary_ranked else None

    recovered_periodic = rect_apply_periodic_consensus(recovered_nms, config)
    recovered_inliers = recovered_periodic.get('inlier_candidates', []) if recovered_periodic.get('ok') else []
    recovered_output = recovered_inliers if recovered_inliers else recovered_nms
    recovered_ranked = sorted(recovered_output, key=lambda item: float(item['hole_score']), reverse=True)
    recovered_best = recovered_ranked[0] if recovered_ranked else None

    promotion_margin = float(recovery_cfg.get('promotion_margin', 0.01))
    min_side_support = float(recovery_cfg.get('min_side_support', 0.85))
    weak_side_upper = float(recovery_cfg.get('weak_side_upper', 0.80))
    weak_shape_upper = float(recovery_cfg.get('weak_shape_upper', 0.50))
    primary_side_support = float(primary_best.get('rectangle_side_support_min', 0.0)) if primary_best else 0.0
    primary_shape = float(primary_best.get('rectangle_completeness', 0.0)) if primary_best else 0.0
    primary_is_weak = primary_best is None or (
        primary_side_support < min_side_support
        or (primary_side_support < weak_side_upper and primary_shape < weak_shape_upper)
    )
    # A recovery mask is produced by closing the primary response.  It is
    # intended to repair fragmented contours, not to replace a valid primary
    # rectangle with a smaller local fragment.  The latter happened on
    # consecutive frames of the same part: the recovered candidate had much
    # stronger sampled side pixels, but only about 72%/75% of the primary
    # long/short dimensions, so its center (and therefore angle) moved.
    # Keep promotion data-driven: compare the two fitted rectangles, never a
    # fixed image position or angle.
    max_size_shrink_ratio = float(
        np.clip(recovery_cfg.get('max_promotion_size_shrink_ratio', 0.8), 0.0, 1.0)
    )
    recovered_size_compatible = True
    if primary_best is not None and recovered_best is not None:
        primary_long = max(float(primary_best.get('long_side_px', 0.0)), 1e-6)
        primary_short = max(float(primary_best.get('short_side_px', 0.0)), 1e-6)
        recovered_long = float(recovered_best.get('long_side_px', 0.0))
        recovered_short = float(recovered_best.get('short_side_px', 0.0))
        recovered_size_compatible = (
            recovered_long >= primary_long * max_size_shrink_ratio
            and recovered_short >= primary_short * max_size_shrink_ratio
        )
        if not recovered_size_compatible:
            reject_stats['recovered_promotion_size_incompatible'] = (
                reject_stats.get('recovered_promotion_size_incompatible', 0) + 1
            )
    promote_recovered = recovered_best is not None and (
        primary_best is None
        or (
            primary_is_weak
            and recovered_size_compatible
            and float(recovered_best['selection_score']) > float(primary_best['selection_score']) + promotion_margin
        )
    )
    accepted = rect_nms_candidates(accepted_primary + accepted_recovered, config) if promote_recovered else primary_nms
    periodic = rect_apply_periodic_consensus(accepted, config)
    inliers = periodic.get('inlier_candidates', []) if periodic.get('ok') else []
    output_candidates = inliers if inliers else accepted
    # A rectangular hole whose long axis is visibly non-tangential is not a
    # valid final reference even when reflection makes its generic image score
    # slightly higher.  Apply this as a final geometry gate (with fallback),
    # rather than making the tangent term dominate every candidate score.
    ranked, tangent_selection = rect_rank_final_candidates(output_candidates, config)
    best = ranked[0] if ranked else None
    warnings: list[str] = []
    min_score = float(config['score']['min_hole_score'])
    if best is None:
        warnings.append('没有方形孔候选通过基础筛选')
    elif float(best['hole_score']) < min_score:
        warnings.append(f"最佳候选分数低于阈值：{best['hole_score']:.3f} < {min_score:.3f}")
    if len(ranked) >= 2:
        margin = float(config['score']['ambiguous_score_margin'])
        difference = float(ranked[0]['hole_score']) - float(ranked[1]['hole_score'])
        if difference <= margin:
            warnings.append(f"最高分与第二高分接近：{ranked[0]['hole_score']:.3f} vs {ranked[1]['hole_score']:.3f}")
    min_support = int(config['periodic']['min_support_count'])
    if periodic.get('ok') and int(periodic.get('unique_slot_count', 0)) < min_support:
        warnings.append(f"60度周期独立位置不足：{periodic.get('unique_slot_count', 0)} < {min_support}")
    return {'annulus': annulus, 'enhanced': enhanced, 'raw_contour_count': primary_contour_count + recovered_contour_count, 'primary_contour_count': primary_contour_count, 'recovered_contour_count': recovered_contour_count, 'recovered_candidate_count': len(accepted_recovered), 'recovered_promoted': promote_recovered, 'primary_candidates': primary_nms, 'recovered_candidates': recovered_nms, 'contour_retrieval_mode': retrieval_name, 'contour_hierarchy_available': retrieval_name in {'tree', 'ccomp'}, 'candidates': accepted, 'best_candidate': best, 'periodic': periodic, 'reject_stats': reject_stats, 'warnings': warnings, 'final_selection_max_tangent_error_deg': tangent_selection['max_tangent_error_deg'], 'final_selection_tangent_qualified_count': tangent_selection['qualified_count'], 'final_selection_tangent_gate_fallback': tangent_selection['fallback'], 'final_selection_phase_alignment_priority': tangent_selection['phase_alignment_priority']}


def rect_detect_rect_features_in_annulus(image: np.ndarray, gray: np.ndarray, center_info: dict[str, Any], ring_mask: np.ndarray, ring_radii: tuple[float, float], config: dict[str, Any]) -> dict[str, Any]:
    """Detect rectangular features with an adaptive low-response fallback.

    The normal path remains unchanged.  The fallback is attempted only when
    both the primary and fragment-recovery paths produce no candidate.  This
    handles low-contrast frames where the rectangle edges are present but the
    90th-percentile response mask breaks them into tiny contours.  Historical
    frames that already produce a candidate therefore keep their original
    result and angle.
    """
    primary = rect__detect_rect_features_in_annulus_once(
        image, gray, center_info, ring_mask, ring_radii, config,
    )
    if primary.get('candidates'):
        primary['adaptive_recovery_applied'] = False
        return primary

    adaptive = config.get('adaptive_response_recovery', {})
    if not bool(adaptive.get('enabled', False)):
        primary['adaptive_recovery_applied'] = False
        return primary

    fallback_percentile = float(adaptive.get('response_percentile', 85.0))
    base_percentile = float(config.get('local_enhance', {}).get('response_percentile', 90.0))
    if fallback_percentile >= base_percentile:
        primary['adaptive_recovery_applied'] = False
        return primary

    fallback_cfg = copy.deepcopy(config)
    fallback_cfg.setdefault('local_enhance', {})['response_percentile'] = fallback_percentile
    if 'morph_kernel' in adaptive:
        fallback_cfg['local_enhance']['morph_kernel'] = int(adaptive['morph_kernel'])
    if 'morph_close_iterations' in adaptive:
        fallback_cfg['local_enhance']['morph_close_iterations'] = int(adaptive['morph_close_iterations'])
    # Prevent recursive fallback when the alternate response also fails.
    fallback_cfg.setdefault('adaptive_response_recovery', {})['enabled'] = False
    fallback_cfg.setdefault('rect_feature', {})['min_radius_consistency'] = float(
        adaptive.get('min_radius_consistency', 0.70)
    )
    fallback = rect__detect_rect_features_in_annulus_once(
        image, gray, center_info, ring_mask, ring_radii, fallback_cfg,
    )
    if fallback.get('candidates'):
        fallback['adaptive_recovery_applied'] = True
        fallback['adaptive_recovery_base_reject_stats'] = primary.get('reject_stats', {})
        fallback.setdefault('warnings', []).insert(
            0, f"低响应自适应恢复：response_percentile {base_percentile:.0f}->{fallback_percentile:.0f}"
        )
        return fallback

    primary['adaptive_recovery_applied'] = False
    primary['adaptive_recovery_attempted'] = True
    primary['adaptive_recovery_reject_stats'] = fallback.get('reject_stats', {})
    return primary

def rect_compute_angle_result(best_candidate: dict[str, Any] | None, periodic: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    if best_candidate is None or not periodic.get('ok'):
        return None
    angle_cfg = config['angle']
    period = float(periodic['period_deg'])
    consensus_phase = float(periodic['phase_mod_period_deg'])
    measured_angle_360 = float(best_candidate['hole_angle_cw_from_vertical_360_deg'])
    measured_phase = measured_angle_360 % period
    reference = float(angle_cfg['reference_angle_deg'])
    period_delta = (measured_phase - reference) % period
    correction = rect_normalize_periodic_delta(reference - measured_phase, period)
    return {'angle_cw_from_vertical_signed_deg': float(best_candidate['hole_angle_cw_from_vertical_signed_deg']), 'angle_cw_from_vertical_360_deg': measured_angle_360, 'angle_mod_60_deg': float(measured_phase), 'measured_angle_mod_period_deg': float(measured_phase), 'phase_mod_period_deg': consensus_phase, 'period_deg': period, 'reference_angle_deg': reference, 'period_delta_angle_deg': float(period_delta), 'rotate_to_target_angle_deg': float(correction), 'angle_source': 'highest_hole_score_rectangle_center', 'angle_output_range': f'[0, {period:.1f})', 'absolute_angle_ambiguous': bool(int(config['periodic']['expected_feature_count']) > 1), 'absolute_angle_note': '六个方形孔相同时，0~360°绝对角存在六重对称歧义；最终输出取最高分矩形中心角并按周期归一化。'}

def rect__angle_arc_points(center: tuple[float, float], radius: float, signed_angle_deg: float) -> list[tuple[int, int]]:
    steps = max(8, int(abs(float(signed_angle_deg)) / 4.0) + 2)
    points: list[tuple[int, int]] = []
    for angle_deg in np.linspace(0.0, float(signed_angle_deg), steps):
        rad = math.radians(float(angle_deg))
        x = float(center[0]) + math.sin(rad) * radius
        y = float(center[1]) - math.cos(rad) * radius
        points.append((int(round(x)), int(round(y))))
    return points

def rect__draw_label(image: np.ndarray, text: str, org: tuple[int, int], scale: float, config: dict[str, Any]) -> None:
    """绘制顶部信息文字；颜色和背景由 config2.debug.style 控制。"""
    debug_cfg = config.get('debug', {})
    style_cfg = debug_cfg.get('style', {})
    font_scale = float(style_cfg.get('info_font_scale', 0.65)) * scale
    thickness = max(1, int(style_cfg.get('info_text_thickness', style_cfg.get('text_thickness', 2))))
    padding = max(0, int(style_cfg.get('label_padding_px', 4)))

    raw_text_color = style_cfg.get('info_text_color_bgr', [0, 0, 255])
    text_color = tuple(int(v) for v in raw_text_color[:3])
    background_enabled = bool(style_cfg.get('info_background_enabled', False))
    raw_bg_color = style_cfg.get('info_background_color_bgr', [0, 0, 0])
    bg_color = tuple(int(v) for v in raw_bg_color[:3])

    (tw, th), baseline = cv.getTextSize(text, cv.FONT_HERSHEY_SIMPLEX, font_scale, thickness)
    x, y = org
    if background_enabled:
        cv.rectangle(
            image,
            (x - padding, y - th - baseline - padding),
            (x + tw + padding, y + baseline + padding),
            bg_color,
            -1,
        )
    cv.putText(image, text, org, cv.FONT_HERSHEY_SIMPLEX, font_scale, text_color, thickness, cv.LINE_AA)

def rect__ascii_warning(text: str) -> str:
    if '最高分与第二高分接近' in text:
        return 'top scores close'
    if '最佳候选分数低于阈值' in text:
        return 'best score below threshold'
    if '周期独立位置不足' in text:
        return 'periodic support slots too few'
    if '没有方形孔候选' in text:
        return 'no valid rectangle candidate'
    return 'warning'

def rect_draw_debug_result(image: np.ndarray, center_info: dict[str, Any], ring_radii: tuple[float, float], detection: dict[str, Any] | None, angle_result: dict[str, Any] | None, warnings: list[str], output_path: str, config: dict[str, Any]) -> None:
    """绘制最终 Debug 图。每一种图元均可通过 config.debug.draw 独立开关。"""
    canvas = image.copy()
    h, w = canvas.shape[:2]
    scale = max(0.8, min(h, w) / 1000.0)
    debug_cfg = config.get('debug', {})
    draw_cfg = debug_cfg.get('draw', {})
    style_cfg = debug_cfg.get('style', {})
    line_scale = max(0.0, float(style_cfg.get('line_thickness_scale', 1.0)))
    thickness = max(1, int(round(line_scale * scale)))
    thin_thickness = max(1, int(style_cfg.get('thin_line_thickness', 1)))
    candidate_radius = max(1, int(round(float(style_cfg.get('candidate_point_radius', 3.0)) * scale)))
    center_marker_size = max(3, int(round(float(style_cfg.get('center_marker_size', 14.0)) * scale)))
    center = (float(center_info['center_x']), float(center_info['center_y']))
    center_i = (int(round(center[0])), int(round(center[1])))
    r_inner, r_outer = ring_radii
    ring_mask: np.ndarray | None = None
    if bool(draw_cfg.get('annulus_overlay', True)):
        ring_mask = rect_build_annulus_mask(canvas.shape, center, r_inner, r_outer)
        overlay = canvas.copy()
        overlay[ring_mask > 0] = (0, 110, 60)
        alpha = float(np.clip(float(style_cfg.get('annulus_overlay_alpha', 0.18)), 0.0, 1.0))
        canvas = cv.addWeighted(overlay, alpha, canvas, 1.0 - alpha, 0)
    if bool(draw_cfg.get('annulus_inner_circle', True)):
        # Blue ring: BGR blue, drawn for both OK and NG debug images.
        cv.circle(canvas, center_i, int(round(r_inner)), (255, 0, 0), thickness, cv.LINE_AA)
    if bool(draw_cfg.get('annulus_outer_circle', True)):
        cv.circle(canvas, center_i, int(round(r_outer)), (255, 0, 0), thickness, cv.LINE_AA)
    if bool(draw_cfg.get('outer_ring_circle', True)):
        cv.circle(canvas, center_i, int(round(float(center_info['center_radius']))), (0, 255, 255), thickness, cv.LINE_AA)
    if bool(draw_cfg.get('outer_ring_search_bounds', True)):
        outer_cfg = config['outer_dark_ring_center']
        search_center = (
            int(round(float(center_info['outer_ring_search_center_x']))),
            int(round(float(center_info['outer_ring_search_center_y']))),
        )
        search_radius_min = float(center_info.get('outer_ring_search_radius_min_px', outer_cfg['search_radius_min_px']))
        search_radius_max = float(center_info.get('outer_ring_search_radius_max_px', outer_cfg['search_radius_max_px']))
        # Purple ring: the configured outer-ring search bounds.
        cv.circle(canvas, search_center, int(round(search_radius_min)), (255, 0, 255), thin_thickness, cv.LINE_AA)
        cv.circle(canvas, search_center, int(round(search_radius_max)), (255, 0, 255), thin_thickness, cv.LINE_AA)
        cv.drawMarker(canvas, search_center, (255, 0, 255), cv.MARKER_TILTED_CROSS, center_marker_size, thin_thickness)
    if bool(draw_cfg.get('center_marker', True)):
        cv.drawMarker(canvas, center_i, (0, 0, 255), cv.MARKER_CROSS, center_marker_size, thickness)
    candidates = detection.get('candidates', []) if detection else []
    best = detection.get('best_candidate') if detection else None
    ranked = sorted(candidates, key=lambda item: float(item.get('selection_score', 0.0)), reverse=True)
    draw_limit = max(0, int(debug_cfg.get('max_draw_candidates', 20)))
    if bool(draw_cfg.get('other_candidate_boxes', True)):
        for index, candidate in enumerate(ranked[:draw_limit]):
            if candidate is best:
                continue
            is_inlier = bool(candidate.get('periodic_inlier', False))
            color = (255, 255, 255) if is_inlier else (180, 0, 255)
            box = np.asarray(candidate['hole_box'], dtype=np.int32).reshape(-1, 2)
            cv.polylines(canvas, [box], True, color, thin_thickness, cv.LINE_AA)
            point = tuple((int(round(v)) for v in candidate['hole_center']))
            if bool(draw_cfg.get('other_candidate_centers', True)):
                cv.circle(canvas, point, candidate_radius, color, -1, cv.LINE_AA)
            if bool(draw_cfg.get('candidate_scores', False)):
                label = f"C{index}:{float(candidate['hole_score']):.2f}/{float(candidate['selection_score']):.2f}/{float(candidate['hole_angle_cw_from_vertical_signed_deg']):+.1f}"
                cv.putText(canvas, label, (point[0] + 6, point[1] - 6), cv.FONT_HERSHEY_SIMPLEX, float(style_cfg.get('candidate_font_scale', 0.42)) * scale, color, max(1, int(style_cfg.get('text_thickness', 1))), cv.LINE_AA)
    if best is not None:
        best_color = (0, 255, 255)
        best_point = tuple((int(round(v)) for v in best['hole_center']))
        if bool(draw_cfg.get('best_candidate_box', True)):
            best_box = np.asarray(best['hole_box'], dtype=np.int32).reshape(-1, 2)
            cv.polylines(canvas, [best_box], True, best_color, thickness, cv.LINE_AA)
        if bool(draw_cfg.get('best_candidate_center', True)):
            cv.circle(canvas, best_point, candidate_radius, best_color, -1, cv.LINE_AA)
        if bool(draw_cfg.get('center_to_best_line', True)):
            cv.line(canvas, center_i, best_point, best_color, thickness, cv.LINE_AA)
        if bool(draw_cfg.get('best_candidate_score', False)):
            label = f"BEST:{float(best['hole_score']):.2f}/{float(best['selection_score']):.2f}/{float(best['hole_angle_cw_from_vertical_signed_deg']):+.1f}"
            cv.putText(canvas, label, (best_point[0] + 6, best_point[1] - 6), cv.FONT_HERSHEY_SIMPLEX, float(style_cfg.get('candidate_font_scale', 0.42)) * scale, best_color, max(1, int(style_cfg.get('text_thickness', 1))), cv.LINE_AA)
    periodic = detection.get('periodic', {}) if detection else {}
    if bool(draw_cfg.get('periodic_lines', True)) and periodic.get('ok'):
        phase = float(periodic['phase_mod_period_deg'])
        period = float(periodic['period_deg'])
        count = int(periodic['expected_feature_count'])
        for index in range(count):
            angle = phase + index * period
            rad = math.radians(angle)
            end = (int(round(center[0] + math.sin(rad) * r_outer)), int(round(center[1] - math.cos(rad) * r_outer)))
            cv.line(canvas, center_i, end, (180, 180, 0), thin_thickness, cv.LINE_AA)
    vertical_top = (int(round(center[0])), int(round(center[1] - r_outer)))
    if bool(draw_cfg.get('vertical_reference_line', True)):
        cv.line(canvas, center_i, vertical_top, (0, 220, 0), thickness, cv.LINE_AA)
    if bool(draw_cfg.get('vertical_reference_text', True)):
        cv.putText(canvas, '0 deg vertical', (vertical_top[0] + 8, vertical_top[1] + 18), cv.FONT_HERSHEY_SIMPLEX, float(style_cfg.get('reference_font_scale', 0.46)) * scale, (0, 220, 0), max(1, int(style_cfg.get('text_thickness', 1))), cv.LINE_AA)
    if best is not None and bool(draw_cfg.get('angle_arc', True)):
        arc_radius = max(28.0 * scale, r_inner * 0.35)
        arc_points = rect__angle_arc_points(center, arc_radius, float(best['hole_angle_cw_from_vertical_signed_deg']))
        if len(arc_points) >= 2:
            cv.polylines(canvas, [np.asarray(arc_points, np.int32)], False, (0, 255, 255), thickness, cv.LINE_AA)
    if bool(draw_cfg.get('info_text', True)):
        search_radius_min = float(center_info.get('outer_ring_search_radius_min_px', config['outer_dark_ring_center']['search_radius_min_px']))
        search_radius_max = float(center_info.get('outer_ring_search_radius_max_px', config['outer_dark_ring_center']['search_radius_max_px']))
        edge_mode = str(center_info.get('outer_ring_edge_selection_mode', 'threshold_run'))
        if edge_mode == 'outward_gradient':
            edge_summary = (
                f"outer_edge=gradient:{float(center_info.get('outer_ring_min_outward_edge_contrast', 0.0)):.1f} "
                f"search={search_radius_min:.1f}-{search_radius_max:.1f} "
                f"inliers={int(center_info['outer_ring_inlier_point_count'])} rms={float(center_info['outer_ring_fit_rms_px']):.2f}"
            )
        else:
            edge_summary = (
                f"outer_threshold=fixed:{float(center_info['outer_ring_threshold_used']):.1f} "
                f"search={search_radius_min:.1f}-{search_radius_max:.1f} "
                f"inliers={int(center_info['outer_ring_inlier_point_count'])} rms={float(center_info['outer_ring_fit_rms_px']):.2f}"
            )
        lines = [f"final_center=({center[0]:.1f},{center[1]:.1f}) outerR={float(center_info['center_radius']):.1f} conf={float(center_info['center_confidence']):.2f}", edge_summary, f'ring={r_inner:.1f}-{r_outer:.1f} full_annulus=true clahe=false']
        if detection:
            lines.append(f"contours={int(detection['raw_contour_count'])} candidates={len(candidates)} retrieval={detection.get('contour_retrieval_mode', 'unknown')}")
            if periodic.get('ok'):
                lines.append(f"phase_mod_{float(periodic['period_deg']):.0f}={float(periodic['phase_mod_period_deg']):.2f} support={int(periodic['support_count'])} slots={int(periodic['unique_slot_count'])}")
        if best is not None:
            lines.append(f"best score={float(best['hole_score']):.3f} selection={float(best['selection_score']):.3f} angle={float(best['hole_angle_cw_from_vertical_signed_deg']):+.2f}")
        if angle_result:
            lines.append(f"output_mod_{float(angle_result['period_deg']):.0f}={float(angle_result['angle_mod_60_deg']):.2f} best_center=true")
            lines.append(f"period_delta={float(angle_result['period_delta_angle_deg']):.2f} rotate={float(angle_result['rotate_to_target_angle_deg']):+.2f}")
        if bool(draw_cfg.get('warning_text', True)):
            for warning in warnings[:3]:
                lines.append('warning: ' + rect__ascii_warning(warning))
        y = int(round(28 * scale))
        line_spacing = max(1, int(round(float(style_cfg.get('info_line_spacing', 30.0)) * scale)))
        for line in lines:
            rect__draw_label(canvas, line, (12, y), scale, config)
            y += line_spacing
    rect__imwrite_unicode(output_path, canvas)


def rect__fallback_debug_geometry(image: np.ndarray, config: dict[str, Any]) -> tuple[dict[str, Any], tuple[float, float]]:
    """Build display-only geometry when center fitting failed.

    The fallback never participates in detection or angle calculation. It only
    makes the configured purple/blue rings visible on an NG/failure image so an
    operator can verify the configured search geometry.
    """
    h, w = image.shape[:2]
    outer_cfg = config.get('outer_dark_ring_center', {})
    feature_cfg = config.get('feature_ring', {})
    offset_x = float(outer_cfg.get('search_center_offset_x', 0.0))
    offset_y = float(outer_cfg.get('search_center_offset_y', 0.0))
    center_x = float(w) * 0.5 + offset_x
    center_y = float(h) * 0.5 + offset_y
    search_min = float(outer_cfg.get('search_radius_min_px', 0.0))
    search_max = float(outer_cfg.get('search_radius_max_px', search_min))
    blue_inner = float(feature_cfg.get('r_feature_inner', 0.0))
    blue_outer = float(feature_cfg.get('r_feature_outer', blue_inner))
    expected_radius = float(outer_cfg.get('expected_radius_px', (search_min + search_max) * 0.5))
    center_info = {
        'center_x': center_x,
        'center_y': center_y,
        'center_radius': expected_radius,
        'center_confidence': 0.0,
        'outer_ring_search_center_x': center_x,
        'outer_ring_search_center_y': center_y,
        'outer_ring_search_radius_min_px': search_min,
        'outer_ring_search_radius_max_px': search_max,
        'outer_ring_threshold_used': float(outer_cfg.get('gray_threshold_value', 0.0)),
        'outer_ring_inlier_point_count': 0,
        'outer_ring_fit_rms_px': 0.0,
    }
    return center_info, (blue_inner, blue_outer)

def rect__save_intermediate_images(stem: str, debug_dir: Path, center_info: dict[str, Any], detection: dict[str, Any] | None, config: dict[str, Any]) -> None:
    """按 config.debug.output_images 中的独立开关保存各中间图。"""
    debug_cfg = config.get('debug', {})
    if not bool(debug_cfg.get('save_intermediate_images', True)):
        return
    output_cfg = debug_cfg.get('output_images', {})
    center_images = {'outer_center_crop_gray': center_info.get('_outer_center_crop_gray'), 'outer_center_threshold_raw': center_info.get('_outer_center_threshold_raw'), 'outer_center_threshold_points': center_info.get('_outer_center_threshold_points'), 'outer_center_fit': center_info.get('_outer_center_fit')}
    for suffix, image in center_images.items():
        if bool(output_cfg.get(suffix, True)) and image is not None:
            rect__imwrite_unicode(str(debug_dir / f'{stem}_{suffix}.png'), image)
    diag = center_info.get('_outer_center_diag') if isinstance(center_info, dict) else None
    if diag is not None and bool(output_cfg.get('outer_center_diag_json', True)):
        with (debug_dir / f'{stem}_outer_center_diag.json').open('w', encoding='utf-8') as file:
            json.dump(diag, file, ensure_ascii=False, indent=2)
    if not detection:
        return
    enhanced = detection['enhanced']
    annulus = detection['annulus']
    images = {'annulus_gray': annulus['gray_roi'], 'annulus_mask': annulus['mask_roi'], 'annulus_smooth': enhanced['smooth'], 'annulus_background': enhanced['background'], 'annulus_edge_norm': np.clip(enhanced['edge_norm'] * 255.0, 0, 255).astype(np.uint8), 'annulus_contrast_norm': np.clip(enhanced['contrast_norm'] * 255.0, 0, 255).astype(np.uint8), 'annulus_response': np.clip(enhanced['response'] * 255.0, 0, 255).astype(np.uint8), 'annulus_response_mask': enhanced['response_mask']}
    for suffix, image in images.items():
        if bool(output_cfg.get(suffix, True)) and image is not None:
            rect__imwrite_unicode(str(debug_dir / f'{stem}_{suffix}.png'), image)

def rect_draw_failure_debug(
    image: np.ndarray,
    message: str,
    failure_stage: str,
    output_path: str,
    config: dict[str, Any],
    center_info: dict[str, Any] | None = None,
    ring_radii: tuple[float, float] | None = None,
) -> None:
    """config2 在任意阶段失败时，至少输出一张带失败阶段和原因的 Debug 图。"""
    # Center fitting can fail after producing only diagnostic metadata (for
    # example a seed candidate count).  That partial dictionary is useful for
    # JSON diagnostics but is not sufficient for drawing.  Always merge it
    # onto the display-only fallback geometry so failures still show the
    # configured purple search bounds and blue feature ring.
    fallback_center, fallback_radii = rect__fallback_debug_geometry(image, config)
    if isinstance(center_info, dict):
        merged_center = dict(fallback_center)
        merged_center.update(center_info)
        center_info = merged_center
    else:
        center_info = fallback_center
    if ring_radii is None:
        ring_radii = fallback_radii
    rect_draw_debug_result(
        image=image,
        center_info=center_info,
        ring_radii=ring_radii,
        detection=None,
        angle_result=None,
        warnings=[f'{failure_stage}: {message}'],
        output_path=output_path,
        config=config,
    )

    # Continue annotating the image that already contains the purple/blue
    # geometry. Starting again from the source image here would erase those
    # overlays immediately before the final save.
    canvas = rect_read_image(output_path)
    h, w = canvas.shape[:2]
    scale = max(0.8, min(h, w) / 1000.0)
    style_cfg = config.get('debug', {}).get('style', {})
    start_x = int(style_cfg.get('info_start_x_px', 20))
    start_y = int(round(float(style_cfg.get('info_start_y_px', 30.0)) * scale))
    spacing = max(1, int(round(float(style_cfg.get('info_line_spacing', 28.0)) * scale)))

    lines = [
        'CONFIG2 DETECTION FAILED',
        f'failure_stage={failure_stage}',
        f'reason={message}',
    ]
    y = start_y
    for line in lines:
        rect__draw_label(canvas, line[:180], (start_x, y), scale, config)
        y += spacing
    rect__imwrite_unicode(output_path, canvas)


def rect__public_center_info(center_info: dict[str, Any]) -> dict[str, Any]:
    keys = ('center_x', 'center_y', 'center_radius', 'feature_scale_radius', 'center_confidence', 'center_method', 'outer_ring_search_center_x', 'outer_ring_search_center_y', 'outer_ring_search_radius_min_px', 'outer_ring_search_radius_max_px', 'outer_ring_center_x', 'outer_ring_center_y', 'outer_ring_radius_px', 'outer_ring_threshold_mode', 'outer_ring_threshold_used', 'outer_ring_threshold_coverage', 'outer_ring_raw_point_count', 'outer_ring_inlier_point_count', 'outer_ring_fit_rms_px', 'outer_ring_center_offset_from_search_px', 'final_center_x', 'final_center_y', 'final_center_radius_px')
    return {key: float(center_info[key]) if isinstance(center_info.get(key), (np.floating, np.integer)) else center_info[key] for key in keys if key in center_info}

def rect__public_candidate(candidate: dict[str, Any] | None) -> dict[str, Any] | None:
    if candidate is None:
        return None
    private_keys = {key for key in candidate if key.startswith('_')}
    public: dict[str, Any] = {}
    for key, value in candidate.items():
        if key in private_keys:
            continue
        if isinstance(value, np.ndarray):
            public[key] = value.tolist()
        elif isinstance(value, tuple):
            public[key] = list(value)
        elif isinstance(value, (np.floating, np.integer)):
            public[key] = float(value)
        else:
            public[key] = value
    return public

def rect__add_flat_output_fields(result: dict[str, Any]) -> None:
    center = result.get('center') or {}
    best = result.get('best_candidate') or {}
    angle = result.get('angle') or {}
    hole_center = best.get('hole_center') or [None, None]
    result['center_x'] = center.get('center_x')
    result['center_y'] = center.get('center_y')
    result['best_hole_x'] = hole_center[0] if len(hole_center) >= 1 else None
    result['best_hole_y'] = hole_center[1] if len(hole_center) >= 2 else None
    result['best_hole_score'] = best.get('hole_score')
    result['angle_cw_from_vertical_signed_deg'] = angle.get('angle_cw_from_vertical_signed_deg')
    result['angle_cw_from_vertical_360_deg'] = angle.get('angle_cw_from_vertical_360_deg')
    result['angle_mod_60_deg'] = angle.get('angle_mod_60_deg')
    result['period_delta_angle_deg'] = angle.get('period_delta_angle_deg')
    result['rotate_to_target_angle_deg'] = angle.get('rotate_to_target_angle_deg')
    result['detection_status'] = 'OK' if result.get('ok') else 'FAIL'
    result['failure_reason'] = '' if result.get('ok') else str(result.get('message', 'unknown'))


def rect__public_ring_overlays(config: dict[str, Any], center_info: dict[str, Any] | None, ring_radii: tuple[float, float] | None) -> dict[str, Any]:
    outer_cfg = config.get('outer_dark_ring_center', {})
    search_min = float((center_info or {}).get('outer_ring_search_radius_min_px', outer_cfg.get('search_radius_min_px', 0.0)))
    search_max = float((center_info or {}).get('outer_ring_search_radius_max_px', outer_cfg.get('search_radius_max_px', search_min)))
    blue_inner, blue_outer = ring_radii or (
        float(config.get('feature_ring', {}).get('r_feature_inner', 0.0)),
        float(config.get('feature_ring', {}).get('r_feature_outer', 0.0)),
    )
    return {
        'purple': {
            'color': 'purple',
            'inner_radius_px': search_min,
            'outer_radius_px': search_max,
            'inner_diameter_px': search_min * 2.0,
            'outer_diameter_px': search_max * 2.0,
        },
        'blue': {
            'color': 'blue',
            'inner_radius_px': float(blue_inner),
            'outer_radius_px': float(blue_outer),
            'inner_diameter_px': float(blue_inner) * 2.0,
            'outer_diameter_px': float(blue_outer) * 2.0,
        },
        'displayed_on_failure': True,
    }

def rect__write_summary_csv(path: Path, results: list[dict[str, Any]]) -> None:
    fields = ['image_name', 'center_x', 'center_y', 'best_hole_x', 'best_hole_y', 'best_hole_score', 'angle_cw_from_vertical_signed_deg', 'angle_cw_from_vertical_360_deg', 'angle_mod_60_deg', 'period_delta_angle_deg', 'rotate_to_target_angle_deg', 'detection_status', 'failure_reason', 'failure_stage', 'debug_image_saved', 'image_path', 'debug_image']
    with path.open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for result in results:
            writer.writerow({key: result.get(key, '') for key in fields})

def rect_process_one_image(image_path: str, config: dict[str, Any]) -> dict[str, Any]:
    output_dir = Path(config['output_dir']).resolve()
    debug_dir = output_dir / 'debug'
    output_dir.mkdir(parents=True, exist_ok=True)
    debug_dir.mkdir(parents=True, exist_ok=True)

    stem = Path(image_path).stem
    debug_path = debug_dir / f'{stem}_debug.jpg'
    warnings: list[str] = []
    detection: dict[str, Any] | None = None
    center_info: dict[str, Any] | None = None
    ring_radii: tuple[float, float] | None = None
    image: np.ndarray | None = None
    failure_stage = 'read_image'
    debug_image_saved = False

    try:
        failure_stage = 'read_image'
        image = rect_read_image(image_path)

        failure_stage = 'preprocess_gray'
        gray = rect_preprocess_gray(image, config)

        failure_stage = 'detect_center'
        center_info = rect_detect_outer_dark_ring_center(gray, config)
        center = (float(center_info['center_x']), float(center_info['center_y']))

        failure_stage = 'resolve_feature_ring'
        ring_radii = rect__resolve_feature_ring_radii(gray.shape, center_info, config)

        failure_stage = 'build_annulus_mask'
        ring_mask = rect_build_annulus_mask(gray.shape, center, *ring_radii)

        failure_stage = 'detect_rect_features'
        detection = rect_detect_rect_features_in_annulus(
            image, gray, center_info, ring_mask, ring_radii, config
        )
        warnings.extend(detection['warnings'])

        failure_stage = 'compute_angle'
        best = detection['best_candidate']
        angle_result = rect_compute_angle_result(best, detection['periodic'], config)
        min_score = float(config['score']['min_hole_score'])
        ok = best is not None and float(best['hole_score']) >= min_score
        message = 'ok' if ok else (warnings[0] if warnings else '未找到可靠方形孔')

        debug_cfg = config.get('debug', {})
        output_image_cfg = debug_cfg.get('output_images', {})
        if bool(debug_cfg.get('save_debug_image', True)) and bool(output_image_cfg.get('final_debug', True)):
            rect_draw_debug_result(
                image, center_info, ring_radii, detection, angle_result,
                warnings, str(debug_path), config,
            )
            debug_image_saved = debug_path.is_file()

        rect__save_intermediate_images(stem, debug_dir, center_info, detection, config)
        periodic_public = {
            key: value for key, value in detection['periodic'].items()
            if key != 'inlier_candidates'
        }
        result = {
            'ok': bool(ok),
            'message': message,
            'image_name': Path(image_path).name,
            'image_path': str(image_path),
            'center': rect__public_center_info(center_info),
            'feature_ring': {
                'r_feature_inner': float(ring_radii[0]),
                'r_feature_outer': float(ring_radii[1]),
                'roi_type': 'full_360_annulus',
            },
            'ring_overlays': rect__public_ring_overlays(config, center_info, ring_radii),
            'processing': {
                'clahe_enabled': False,
                'annulus_blur_ksize': int(config['local_enhance']['blur_ksize']),
                'response_threshold': float(detection['enhanced']['response_threshold']),
                'raw_contour_count': int(detection['raw_contour_count']),
                'primary_contour_count': int(detection.get('primary_contour_count', 0)),
                'recovered_contour_count': int(detection.get('recovered_contour_count', 0)),
                'recovered_candidate_count': int(detection.get('recovered_candidate_count', 0)),
                'recovered_promoted': bool(detection.get('recovered_promoted', False)),
                'contour_retrieval_mode': str(detection.get('contour_retrieval_mode', 'unknown')),
                'accepted_candidate_count': len(detection['candidates']),
                'final_selection_max_tangent_error_deg': float(detection.get('final_selection_max_tangent_error_deg', float('inf'))),
                'final_selection_tangent_qualified_count': int(detection.get('final_selection_tangent_qualified_count', 0)),
                'final_selection_tangent_gate_fallback': bool(detection.get('final_selection_tangent_gate_fallback', False)),
                'final_selection_phase_alignment_priority': bool(detection.get('final_selection_phase_alignment_priority', False)),
                'adaptive_recovery_applied': bool(detection.get('adaptive_recovery_applied', False)),
                'adaptive_recovery_base_reject_stats': detection.get('adaptive_recovery_base_reject_stats', {}),
                'reject_stats': detection['reject_stats'],
            },
            'periodic_consensus': periodic_public,
            'angle': angle_result,
            'best_candidate': rect__public_candidate(best),
            'candidates': [rect__public_candidate(item) for item in detection['candidates']],
            'warnings': warnings,
            'debug_image': str(debug_path),
            'debug_image_saved': bool(debug_image_saved),
            'failure_stage': '' if ok else 'quality_check',
        }
        rect__add_flat_output_fields(result)

    except Exception as exc:
        message = str(exc)
        if isinstance(exc, RectCenterDebugError):
            center_info = exc.center_info
        debug_cfg = config.get('debug', {})
        output_image_cfg = debug_cfg.get('output_images', {})
        save_failure_debug = bool(debug_cfg.get('save_failure_debug_image', True))
        save_final_debug = bool(debug_cfg.get('save_debug_image', True)) and bool(
            output_image_cfg.get('final_debug', True)
        )

        if image is not None and save_failure_debug and save_final_debug:
            try:
                rect_draw_failure_debug(
                    image=image,
                    message=message,
                    failure_stage=failure_stage,
                    output_path=str(debug_path),
                    config=config,
                    center_info=center_info,
                    ring_radii=ring_radii,
                )
                debug_image_saved = debug_path.is_file()
            except Exception as debug_exc:
                print(f'[WARNING] config2 失败调试图保存失败：{debug_exc}', file=sys.stderr)

        if center_info is not None:
            try:
                rect__save_intermediate_images(stem, debug_dir, center_info, detection, config)
            except Exception as intermediate_exc:
                print(f'[WARNING] config2 中间图保存失败：{intermediate_exc}', file=sys.stderr)

        result = {
            'ok': False,
            'message': message,
            'image_name': Path(image_path).name,
            'image_path': str(image_path),
            'center': rect__public_center_info(center_info) if center_info is not None else None,
            'feature_ring': (
                {
                    'r_feature_inner': float(ring_radii[0]),
                    'r_feature_outer': float(ring_radii[1]),
                    'roi_type': 'full_360_annulus',
                }
                if ring_radii is not None else None
            ),
            'ring_overlays': rect__public_ring_overlays(config, center_info, ring_radii),
            'processing': None,
            'periodic_consensus': None,
            'angle': None,
            'best_candidate': None,
            'candidates': [],
            'warnings': [message],
            'debug_image': str(debug_path),
            'debug_image_saved': bool(debug_image_saved),
            'failure_stage': failure_stage,
        }
        rect__add_flat_output_fields(result)

    result_path = output_dir / f'{stem}_result.json'
    with result_path.open('w', encoding='utf-8') as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
    result['result_json'] = str(result_path)
    return result

def rect_process_folder(input_path: str, config: dict[str, Any]) -> list[dict[str, Any]]:
    path = Path(input_path)
    if path.is_file():
        image_paths = [path]
    elif path.is_dir():
        image_paths = sorted((item for item in path.iterdir() if item.suffix.lower() in rect_IMAGE_EXTENSIONS))
    else:
        raise FileNotFoundError(f'输入路径不存在：{input_path}')
    if not image_paths:
        raise RuntimeError(f'没有找到图片：{input_path}')
    results = [rect_process_one_image(str(item), config) for item in image_paths]
    output_dir = Path(config['output_dir']).resolve()
    with (output_dir / 'results.json').open('w', encoding='utf-8') as file:
        json.dump(results, file, ensure_ascii=False, indent=2)
    rect__write_summary_csv(output_dir / 'results.csv', results)
    return results

def rect_parse_args(argv: list[str] | None=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='完整环形 ROI 浅矩形孔角度检测')
    parser.add_argument('--input', '-i', default=None, help='输入图片或文件夹')
    parser.add_argument('--config', '-c', default=None, help='配置文件；默认读取程序同目录 config.json')
    parser.add_argument('--output-dir', '-o', default=None, help='输出目录')
    return parser.parse_args(argv)

def rect_main(argv: list[str] | None=None) -> int:
    args = rect_parse_args(argv)
    try:
        config = rect_load_config(args.config)
        if args.input:
            input_path = Path(args.input).expanduser()
            config['input_path'] = str((Path.cwd() / input_path).resolve() if not input_path.is_absolute() else input_path.resolve())
        if args.output_dir:
            output_path = Path(args.output_dir).expanduser()
            config['output_dir'] = str((Path.cwd() / output_path).resolve() if not output_path.is_absolute() else output_path.resolve())
        results = rect_process_folder(config['input_path'], config)
        ok_count = sum((1 for result in results if result.get('ok')))
        print(f'processed={len(results)} ok={ok_count} fail={len(results) - ok_count}')
        return 0 if ok_count == len(results) else 2
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1

# =============================================================================
# 统一入口和算法切换
# =============================================================================

# 现场更换盖板时只改这里："config1" 或 "config2"。
# 命令行 --algorithm 的优先级高于此处设置。
ACTIVE_ALGORITHM = "config2"
CONFIG1_FILENAME = "config1.json"
CONFIG2_FILENAME = "config2.json"
UNIFIED_ANGLE_CONVENTION = "0deg=up, 90deg=right, clockwise in image coordinate"


def _script_dir() -> Path:
    return Path(__file__).resolve().parent


def _resolve_sibling_config(filename: str, explicit_path: str | None) -> Path:
    path = Path(explicit_path).expanduser() if explicit_path else _script_dir() / filename
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    else:
        path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"配置文件不存在：{path}")
    return path


def _normalize_algorithm(value: str | None) -> str:
    key = str(value or ACTIVE_ALGORITHM).strip().lower()
    aliases = {
        "1": "config1", "config1": "config1", "top1": "config1",
        "circle": "config1", "ellipse": "config1", "edge": "config1",
        "2": "config2", "config2": "config2", "top2": "config2",
        "rect": "config2", "rectangle": "config2",
    }
    if key not in aliases:
        raise ValueError("algorithm 只允许 config1/config2（也支持 1/2、top1/top2）")
    return aliases[key]


def _resolve_input_path(raw: str | None, base_dir: Path) -> str | None:
    if raw is None:
        return None
    p = Path(raw).expanduser()
    return str((base_dir / p).resolve() if not p.is_absolute() else p.resolve())


def _config1_targets(input_path: str) -> list[str]:
    p = Path(input_path)
    if p.is_file():
        if p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"}:
            raise ValueError(f"输入文件不是支持的图片格式：{p}")
        return [str(p)]
    if p.is_dir():
        targets = list(top1_iter_images(str(p)))
        if not targets:
            raise RuntimeError(f"文件夹内没有支持的图片：{p}")
        return targets
    raise FileNotFoundError(f"输入路径不存在：{p}")



def run_config1(
    input_path: str | None,
    config_path: Path,
    output_dir: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """运行 config1；目标角度直接来自 config1.angle.specified_angle_deg。"""
    cfg = top1_load_config(str(config_path))
    config_dir = config_path.parent

    if output_dir:
        root = Path(output_dir).expanduser()
        root = (Path.cwd() / root).resolve() if not root.is_absolute() else root.resolve()
        cfg['output']['debug_dir'] = str(root / 'debug')
        cfg['output']['result_dir'] = str(root / 'results')

    default_input = str(cfg.get('input_path', 'images'))
    resolved_input = _resolve_input_path(input_path or default_input, config_dir)
    if not resolved_input:
        raise ValueError('config1 未配置输入路径；默认应为程序同目录的 images 文件夹')
    targets = _config1_targets(resolved_input)

    specified_angle = float(cfg.get('angle', {}).get('specified_angle_deg', 0.0)) % 360.0
    period = float(cfg.get('edge', {}).get('period_deg', 60.0))
    print(
        f'[CONFIG1 ANGLE] specified={specified_angle:.3f} deg, '
        f'period={period:.3f} deg, error=measured-specified, clockwise positive'
    )
    print(
        '[CONFIG1 ANGLE CHECK] measured=342.000 specified=0.000 '
        f'periodic_error={top1_periodic_angle_error(342.0, 0.0, period):+.3f} deg'
    )

    results: list[dict[str, Any]] = []
    for image_path in targets:
        analysis = top1_analyze_image(image_path, cfg)
        result = top1_result_from_analysis(analysis, cfg)
        result['algorithm'] = 'config1'
        result['config_file'] = str(config_path)
        result['angle_convention'] = UNIFIED_ANGLE_CONVENTION
        if bool(cfg['common'].get('debug', True)):
            paths = top1_save_debug_images(analysis, cfg, result)
            result['debug_paths'] = paths
        results.append(result)

    top1_save_results(results, cfg, None, None)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return results, 0 if all(item.get('ok') for item in results) else 2

def run_config2(
    input_path: str | None,
    config_path: Path,
    output_dir: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """运行 config2 对应的完整环带浅矩形孔算法。"""
    cfg = rect_load_config(str(config_path))
    config_dir = config_path.parent

    default_input = str(cfg.get("input_path", "images"))
    resolved_input = _resolve_input_path(input_path or default_input, config_dir)
    if resolved_input:
        cfg["input_path"] = resolved_input
    if output_dir:
        out = Path(output_dir).expanduser()
        cfg["output_dir"] = str((Path.cwd() / out).resolve() if not out.is_absolute() else out.resolve())

    results = rect_process_folder(cfg["input_path"], cfg)
    for result in results:
        result["algorithm"] = "config2"
        result["config_file"] = str(config_path)
        result["angle_convention"] = UNIFIED_ANGLE_CONVENTION

    # process_folder 已保存原始结果；这里覆盖 results.json，使统一字段也落盘。
    output_root = Path(cfg["output_dir"]).resolve()
    with (output_root / "results.json").open("w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(json.dumps(results, ensure_ascii=False, indent=2))
    return results, 0 if all(item.get("ok") for item in results) else 2



def parse_unified_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            '统一盖板检测：config1 使用手动指定角度，不再使用基准图；'
            'config2 使用浅矩形孔算法。统一竖直向上为 0°。'
        )
    )
    parser.add_argument(
        '--algorithm', '-a', default=None,
        help=f'选择算法：config1 或 config2；默认使用脚本内 ACTIVE_ALGORITHM={ACTIVE_ALGORITHM}',
    )
    parser.add_argument(
        '--input', '-i', default=None,
        help='输入图片或图片文件夹；不填写时读取所选 config 的 input_path',
    )
    parser.add_argument(
        '--config1', default=None,
        help=f'config1 路径；默认程序同目录/{CONFIG1_FILENAME}',
    )
    parser.add_argument(
        '--config2', default=None,
        help=f'config2 路径；默认程序同目录/{CONFIG2_FILENAME}',
    )
    parser.add_argument('--output-dir', '-o', default=None, help='临时覆盖所选算法的输出目录')
    return parser.parse_args(argv)


def unified_main(argv: list[str] | None = None) -> int:
    args = parse_unified_args(argv)
    try:
        algorithm = _normalize_algorithm(args.algorithm)
        print(f'[BUILD] {BUILD_VERSION}')
        print(f'[MODE] algorithm={algorithm}')
        print(f'[ANGLE] {UNIFIED_ANGLE_CONVENTION}')

        if algorithm == 'config1':
            config1_path = _resolve_sibling_config(CONFIG1_FILENAME, args.config1)
            print(f'[CONFIG1] {config1_path}')
            _, code = run_config1(
                input_path=args.input,
                config_path=config1_path,
                output_dir=args.output_dir,
            )
            return code

        config2_path = _resolve_sibling_config(CONFIG2_FILENAME, args.config2)
        print(f'[CONFIG2] {config2_path}')
        _, code = run_config2(
            input_path=args.input,
            config_path=config2_path,
            output_dir=args.output_dir,
        )
        return code
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(unified_main())
