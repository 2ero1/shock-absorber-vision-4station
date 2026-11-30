from __future__ import annotations
import cv2
import numpy as np

_DEBUG_POINTS: np.ndarray | None = None

def circle_edge_support(edges: np.ndarray, cx: float, cy: float, radius: float, radial_tol: int = 8) -> float:
    """在圆周法向邻域内统计边缘支持，避免边缘偏移1~2像素时支持率被算成0。"""
    theta = np.linspace(0, 2 * np.pi, 720, endpoint=False)
    support = np.zeros(theta.shape, dtype=bool)
    for offset in range(-radial_tol, radial_tol + 1):
        xx = np.round(cx + (radius + offset) * np.cos(theta)).astype(int)
        yy = np.round(cy + (radius + offset) * np.sin(theta)).astype(int)
        valid = (xx >= 0) & (xx < edges.shape[1]) & (yy >= 0) & (yy < edges.shape[0])
        support[valid] |= edges[yy[valid], xx[valid]] > 0
    return float(np.mean(support))

def fit_seed(image: np.ndarray, prepared_gray: np.ndarray | None = None,
             coordinate_scale: float = 1.0) -> tuple[float, float, float, float]:
    """在图像中央工件区域搜索内圆，返回原图 cx, cy, radius, edge_support。"""
    h, w = image.shape[:2]
    target_w = min(1800, w)
    scale = target_w / float(w)
    if prepared_gray is None:
        small = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
        gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 1.2)
    else:
        gray = prepared_gray
    # Hough only provides a coarse seed; final edge fitting still uses the full 1800px gray image.
    detection_scale = min(1.0, 600.0 / gray.shape[1])
    if detection_scale < 1.0:
        detect_gray = cv2.resize(
            gray,
            (round(gray.shape[1] * detection_scale), round(gray.shape[0] * detection_scale)),
            interpolation=cv2.INTER_AREA,
        )
    else:
        detect_gray = gray
    output_scale = scale * coordinate_scale * detection_scale
    sh, sw = detect_gray.shape
    # 只在图像中央区域搜索，排除外部无影环和边缘工件孔。
    x0, x1 = int(sw * 0.25), int(sw * 0.75)
    y0, y1 = int(sh * 0.22), int(sh * 0.82)
    roi = detect_gray[y0:y1, x0:x1]
    min_r = max(32, int(sw * 0.075))
    max_r = int(sw * 0.14)
    circles = cv2.HoughCircles(roi, cv2.HOUGH_GRADIENT, dp=1.0, minDist=max(80, int(sw * 0.12)),
                               param1=110, param2=24, minRadius=min_r, maxRadius=max_r)
    if circles is None:
        circles = cv2.HoughCircles(roi, cv2.HOUGH_GRADIENT, dp=1.0, minDist=max(80, int(sw * 0.12)),
                                   param1=90, param2=18, minRadius=min_r, maxRadius=max_r)
    if circles is None:
        cx, cy = sw / 2.0, sh / 2.0
        radius = min(sw, sh) * 0.13
        return cx / output_scale, cy / output_scale, radius / output_scale, 0.0
    edges = cv2.Canny(roi, 30, 100)
    candidates = []
    expected_cx, expected_cy = sw / 2.0, sh / 2.0
    max_center_offset = min(sw, sh) * 0.10
    expected_radius = sw * 0.13
    for x, y, r in np.asarray(circles[0], dtype=np.float32):
        gx, gy = float(x + x0), float(y + y0)
        center_offset = float(np.hypot(gx - expected_cx, gy - expected_cy))
        if center_offset > max_center_offset:
            continue
        support = circle_edge_support(edges, gx - x0, gy - y0, float(r))
        # 支持率相同时优先选择靠近图像中心、半径接近产品内圆先验的候选。
        center_score = center_offset / max_center_offset
        radius_score = abs(float(r) - expected_radius) / expected_radius
        score = support - 0.20 * center_score - 0.10 * radius_score
        candidates.append((score, support, gx, gy, float(r)))
    if not candidates:
        # Hough没有给出可信候选时，使用治具/相机固定视野的中心先验，避免跳到外部结构。
        fallback = []
        # 在图像中心附近做小范围圆心/半径网格搜索，避免Hough被工件斜边吸引。
        for dy in np.arange(-0.04 * sh, 0.041 * sh, 8):
            for dx in np.arange(-0.04 * sw, 0.041 * sw, 8):
                for rr in np.arange(0.10 * sw, 0.171 * sw, 4):
                    fx, fy = expected_cx + dx, expected_cy + dy
                    score = circle_edge_support(edges, fx - x0, fy - y0, rr)
                    center_penalty = 0.25 * min(1.0, float(np.hypot(dx, dy)) / max_center_offset)
                    prior = 0.05 * (1.0 - min(1.0, abs(rr - expected_radius) / expected_radius))
                    fallback.append((score + prior - center_penalty, score, fx, fy, rr))
        _, support, cx, cy, radius = max(fallback, key=lambda item: item[0])
        return cx / output_scale, cy / output_scale, radius / output_scale, support
    _, support, cx, cy, radius = max(candidates, key=lambda item: item[0])
    return cx / output_scale, cy / output_scale, radius / output_scale, support

def _polar(gray: np.ndarray, cx: float, cy: float,
           radii: np.ndarray, theta: np.ndarray) -> np.ndarray:
    rr, tt = np.meshgrid(radii, theta, indexing="ij")
    mx = (cx + rr * np.cos(tt)).astype(np.float32)
    my = (cy + rr * np.sin(tt)).astype(np.float32)
    return cv2.remap(gray, mx, my, cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REPLICATE)

def _find_hole(gray: np.ndarray, prior: tuple[float, float]) -> tuple[float, float, float] | None:
    """在旧圆心附近找中央黑孔，避免把外部暗环当成黑孔。

    黑孔不是用一个固定像素半径找，而是用连通域的相对尺寸、圆度和
    与上一阶段圆心的距离共同约束。这样手动摆放产生的圆心漂移不会被
    强制拉回图像中心。
    """
    sh, sw = gray.shape
    px, py = prior
    half = int(0.14 * min(sw, sh))
    xa = max(0, int(round(px)) - half)
    ya = max(0, int(round(py)) - half)
    xb = min(sw, int(round(px)) + half)
    yb = min(sh, int(round(py)) + half)
    roi = gray[ya:yb, xa:xb]
    if roi.size == 0:
        return None

    rh, rw = roi.shape
    ox, oy = px - xa, py - ya
    candidates: list[tuple[float, float, float, float, float]] = []
    # 多个相对阈值应对不同曝光；不依赖一个固定灰度值。
    thresholds = np.percentile(roi, [3, 5, 7, 10, 13, 16]).astype(np.float32)
    thresholds = np.unique(np.clip(thresholds, 20.0, 110.0))
    for threshold in thresholds:
        mask = (roi <= float(threshold)).astype(np.uint8)
        count, labels, stats, centers = cv2.connectedComponentsWithStats(mask, 8)
        for index in range(1, count):
            area = float(stats[index, cv2.CC_STAT_AREA])
            bw = float(stats[index, cv2.CC_STAT_WIDTH])
            bh = float(stats[index, cv2.CC_STAT_HEIGHT])
            if area < 0.0015 * rw * rh or bw < 0.035 * sw or bh < 0.035 * sw:
                continue
            if bw > 0.16 * sw or bh > 0.16 * sw:
                continue
            aspect = min(bw, bh) / max(bw, bh)
            if aspect < 0.72:
                continue
            cx, cy = centers[index]
            offset = float(np.hypot(cx - ox, cy - oy))
            if offset > 0.11 * min(sw, sh):
                continue
            fill = area / max(1.0, bw * bh)
            # 黑孔应是近似圆形、面积较大且靠近上一阶段中心。
            score = 2.0 * fill + 0.7 * min(1.0, area / (0.03 * sw * sw))
            score -= 1.8 * min(1.0, offset / (0.11 * min(sw, sh)))
            candidates.append((score, cx + xa, cy + ya, 0.5 * max(bw, bh), area))
    if not candidates:
        return None
    _, cx, cy, radius, _ = max(candidates, key=lambda item: item[0])
    return float(cx), float(cy), float(radius)

def _circle_fit(points: np.ndarray) -> tuple[float, float, float, float]:
    if len(points) < 50:
        raise ValueError("边缘点不足")

    def solve(pts: np.ndarray) -> tuple[float, float, float]:
        x = pts[:, 0].astype(np.float64)
        y = pts[:, 1].astype(np.float64)
        mat = np.column_stack((2.0 * x, 2.0 * y, np.ones_like(x)))
        rhs = x * x + y * y
        cx, cy, c = np.linalg.lstsq(mat, rhs, rcond=None)[0]
        radius = float(np.sqrt(max(1.0, cx * cx + cy * cy + c)))
        return float(cx), float(cy), radius

    cx, cy, radius = solve(points)
    residual = np.abs(np.hypot(points[:, 0] - cx, points[:, 1] - cy) - radius)
    keep = residual <= max(5.0, float(np.percentile(residual, 75)))
    if int(np.count_nonzero(keep)) >= 50:
        cx, cy, radius = solve(points[keep])
    residual = np.abs(np.hypot(points[:, 0] - cx, points[:, 1] - cy) - radius)
    support = float(np.mean(residual <= 6.0))
    return cx, cy, radius, support

def _edge_points(gray: np.ndarray, cx: float, cy: float,
                 hole_radius: float, radius_hint: float | None = None):
    sh, sw = gray.shape
    if radius_hint is None:
        # 黑孔外侧只搜索第一条完整白到黑过渡，范围按图像比例确定。
        r_min = max(1.20 * hole_radius, 0.050 * sw)
        r_max = min(r_min + 0.16 * sw, 0.22 * sw)
    else:
        # 第二次扫描只在第一次候选附近重新找，避免跳到后面的外圆。
        span = 0.035 * sw
        r_min = max(1.15 * hole_radius, radius_hint - span)
        r_max = min(0.22 * sw, radius_hint + span)
    if r_max <= r_min + 12:
        return None

    theta = np.linspace(0.0, 2.0 * np.pi, 720, endpoint=False)
    radii = np.arange(r_min, r_max + 1.0, 1.0, dtype=np.float32)
    polar = _polar(gray, cx, cy, radii, theta)
    profile = np.median(polar, axis=1).astype(np.float32)
    profile = cv2.GaussianBlur(profile.reshape(-1, 1), (1, 9), 0).ravel()
    grad = profile[:-2] - profile[2:]
    if len(grad) < 20:
        return None

    # 从黑孔外侧向外找第一条有足够角向覆盖的白到黑过渡。
    start = max(1, int(0.05 * len(grad)))
    peaks = [i for i in range(start + 1, len(grad) - 1)
             if grad[i] >= grad[i - 1] and grad[i] >= grad[i + 1] and grad[i] > 0]
    if not peaks:
        return None

    ranked = []
    peak_floor = max(3.0, 0.20 * float(np.max(grad)))
    for index in peaks:
        if float(grad[index]) < peak_floor:
            continue
        candidate_r = float(radii[index + 1])
        local = np.arange(max(r_min, candidate_r - 16.0),
                          min(r_max, candidate_r + 16.0) + 1.0, 1.0, dtype=np.float32)
        lp = _polar(gray, cx, cy, local, theta)
        lg = lp[:-2] - lp[2:]
        strength = np.max(lg, axis=0)
        valid = strength >= max(1.5, float(np.percentile(strength, 45)))
        coverage = float(np.mean(valid))
        if coverage >= 0.52:
            ranked.append((candidate_r, coverage, float(np.median(strength[valid]))))
    if not ranked:
        candidate_r = float(radii[int(peaks[0]) + 1])
    else:
        # 目标是黑孔外侧第一条完整圆环，不让后面的强外圆抢走候选。
        candidate_r = min(ranked, key=lambda item: item[0])[0]

    local = np.arange(max(r_min, candidate_r - 18.0),
                      min(r_max, candidate_r + 18.0) + 1.0, 1.0, dtype=np.float32)
    lp = _polar(gray, cx, cy, local, theta)
    lg = lp[:-2] - lp[2:]
    edge_index = np.argmax(lg, axis=0) + 1
    edge_strength = np.max(lg, axis=0)
    edge_r = local[edge_index].astype(np.float32)

    # 用白侧/黑侧中点确定过渡带中心，减少由光照宽度造成的系统偏差。
    center_index = int(np.argmin(np.abs(local - candidate_r)))
    left0, left1 = max(0, center_index - 18), max(1, center_index - 7)
    right0, right1 = min(len(local), center_index + 7), min(len(local), center_index + 18)
    if left1 > left0 and right1 > right0:
        inside = np.median(lp[left0:left1], axis=0)
        outside = np.median(lp[right0:right1], axis=0)
        level = 0.5 * (inside + outside)
        for j in range(lp.shape[1]):
            values = lp[:, j]
            cross = np.flatnonzero((values[:-1] >= level[j]) & (values[1:] <= level[j]))
            if len(cross):
                k = int(cross[np.argmin(np.abs(local[cross] - candidate_r))])
                edge_r[j] = float(local[k] + 0.5)

    valid = edge_strength >= max(1.5, float(np.percentile(edge_strength, 35)))
    points = np.column_stack((cx + edge_r[valid] * np.cos(theta[valid]),
                              cy + edge_r[valid] * np.sin(theta[valid])))
    return points, candidate_r

def fit_inner_circle(image: np.ndarray) -> tuple[float, float, float, float]:
    global _DEBUG_POINTS
    _DEBUG_POINTS = None
    h, w = image.shape[:2]
    scale = min(1800, w) / float(w)
    small = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 1.2)
    old_cx, old_cy, old_radius, _ = fit_seed(small, prepared_gray=gray, coordinate_scale=scale)
    hole = _find_hole(gray, (old_cx * scale, old_cy * scale))
    if hole is None:
        # 黑孔候选失败时仍允许沿旧圆心搜索，但不把旧半径当作目标半径。
        hx, hy, hr = old_cx * scale, old_cy * scale, 0.050 * gray.shape[1]
    else:
        hx, hy, hr = hole
    found = _edge_points(gray, hx, hy, hr)
    if found is None:
        return hx / scale, hy / scale, 0.0, 0.0
    points, _ = found
    try:
        cx, cy, radius, support = _circle_fit(points)
    except ValueError:
        return hx / scale, hy / scale, 0.0, 0.0

    # 用拟合后的圆心重新扫描一次，允许黑孔圆心与内嵌圆圆心有小偏差。
    refined = _edge_points(gray, cx, cy, hr, radius)
    if refined is not None:
        refined_points, _ = refined
        try:
            cx, cy, radius, support = _circle_fit(refined_points)
            points = refined_points
        except ValueError:
            pass
    _DEBUG_POINTS = points / scale
    return cx / scale, cy / scale, radius / scale, support
