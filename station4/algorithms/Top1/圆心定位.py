from __future__ import annotations

"""仅从中央内部亮圆内缘稳健拟合圆心；不使用外壳亮圆。"""
from typing import Dict, Tuple
import cv2
import numpy as np


def fit_circle(points: np.ndarray) -> Tuple[float, float, float]:
    """代数最小二乘圆拟合，返回 cx、cy、r。"""
    p = np.asarray(points, dtype=np.float64)
    a = np.c_[2.0 * p[:, 0], 2.0 * p[:, 1], np.ones(len(p))]
    b = p[:, 0] ** 2 + p[:, 1] ** 2
    cx, cy, c = np.linalg.lstsq(a, b, rcond=None)[0]
    r = float(np.sqrt(max(0.0, c + cx * cx + cy * cy)))
    return float(cx), float(cy), r


def local_inner_seed(gray: np.ndarray) -> Tuple[float, float, float]:
    """从中央亮环的灰度阈值轮廓得到内缘初值。"""
    h, w = gray.shape
    sx, sy = w // 2, h // 2
    half = 500
    x0, y0 = sx - half, sy - half
    roi = gray[y0 : y0 + 2 * half, x0 : x0 + 2 * half]
    mask = (roi > 180).astype(np.uint8)
    n, labels, stats, centers = cv2.connectedComponentsWithStats(mask, 8)
    ids = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] > 5000]
    if not ids:
        raise RuntimeError("中央亮环阈值区域未形成有效连通域")
    ids.sort(key=lambda i: (centers[i][0] - half) ** 2 + (centers[i][1] - half) ** 2)
    comp = (labels == ids[0]).astype(np.uint8)
    contours, _ = cv2.findContours(comp, cv2.RETR_TREE, cv2.CHAIN_APPROX_NONE)
    candidates = []
    for contour in contours:
        if len(contour) < 500:
            continue
        p = contour[:, 0, :].astype(np.float64)
        rr = np.sqrt((p[:, 0] - half) ** 2 + (p[:, 1] - half) ** 2)
        med = float(np.median(rr))
        if not 120.0 <= med <= 220.0:
            continue
        cx, cy, rad = fit_circle(p)
        center_dist = float(np.hypot(cx - half, cy - half))
        candidates.append((center_dist, abs(rad - 165.0), cx, cy, rad))
    if not candidates:
        raise RuntimeError("中央亮环内缘未找到可拟合轮廓")
    _, _, cx, cy, rad = min(candidates)
    return x0 + cx, y0 + cy, rad


def sample_inner_edge(gray: np.ndarray, center: Tuple[float, float]) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """沿角度采样暗孔到亮环的正梯度峰。"""
    cx, cy = center
    n_angle = 1440
    theta = np.linspace(0.0, 2.0 * np.pi, n_angle, endpoint=False)
    radii = np.arange(130.0, 210.0, 0.5, dtype=np.float32)
    x = (cx + np.cos(theta)[:, None] * radii[None, :]).astype(np.float32)
    y = (cy + np.sin(theta)[:, None] * radii[None, :]).astype(np.float32)
    prof = np.empty_like(x, dtype=np.float32)
    for i in range(n_angle):
        prof[i] = cv2.remap(gray, x[i][None, :], y[i][None, :], cv2.INTER_LINEAR).ravel()
    prof = cv2.GaussianBlur(prof, (0, 0), 1.2)
    grad = np.gradient(prof, radii, axis=1)
    idx = np.argmax(grad, axis=1)
    edge_r = radii[idx].astype(np.float64)
    edge_strength = grad[np.arange(n_angle), idx].astype(np.float64)
    points = np.c_[cx + np.cos(theta) * edge_r, cy + np.sin(theta) * edge_r]
    return points, edge_r, edge_strength


def robust_edge_fit(gray: np.ndarray) -> Dict[str, float | int]:
    seed_cx, seed_cy, seed_r = local_inner_seed(gray)
    cx, cy = seed_cx, seed_cy
    all_r = np.array([])
    strengths = np.array([])
    points = np.empty((0, 2))
    for _ in range(2):
        points, all_r, strengths = sample_inner_edge(gray, (cx, cy))
        cx, cy, rad = fit_circle(points)
        residual = np.hypot(points[:, 0] - cx, points[:, 1] - cy) - rad
        good = np.abs(residual - np.median(residual)) <= 3.0
        if good.sum() < 500:
            good = np.ones(len(points), dtype=bool)
        cx, cy, rad = fit_circle(points[good])
    residual = np.hypot(points[:, 0] - cx, points[:, 1] - cy) - rad
    good = np.abs(residual - np.median(residual)) <= 3.0
    if good.sum() >= 500:
        cx, cy, rad = fit_circle(points[good])
    edge_r = np.hypot(points[:, 0] - cx, points[:, 1] - cy)
    return {
        "center_x_px": float(cx),
        "center_y_px": float(cy),
        "radius_px": float(rad),
        "diameter_px": float(2.0 * rad),
        "edge_radius_median_px": float(np.median(edge_r)),
        "edge_radius_p05_px": float(np.percentile(edge_r, 5)),
        "edge_radius_p95_px": float(np.percentile(edge_r, 95)),
        "edge_points": points,
        "edge_strength_median": float(np.median(strengths)),
        "edge_points_used": int(good.sum()),
        "edge_points_total": int(len(points)),
        "seed_center_x_px": float(seed_cx),
        "seed_center_y_px": float(seed_cy),
        "seed_radius_px": float(seed_r),
    }

