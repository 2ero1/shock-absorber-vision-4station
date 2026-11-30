from __future__ import annotations

"""Top2黑带径向候选边与稳健圆拟合。"""
import cv2
import numpy as np
SCALE = 0.25
NANG = 720


def robust_circle(points: np.ndarray, init: np.ndarray) -> tuple[np.ndarray, float, np.ndarray, np.ndarray]:
    pts = np.asarray(points, dtype=float)
    keep = np.ones(len(pts), dtype=bool)
    center = np.asarray(init, dtype=float)
    radius = float(np.median(np.linalg.norm(pts - center, axis=1)))
    for _ in range(12):
        q = pts[keep]
        if len(q) < 20:
            break
        A = np.c_[2.0 * q[:, 0], 2.0 * q[:, 1], np.ones(len(q))]
        b = q[:, 0] ** 2 + q[:, 1] ** 2
        sol, *_ = np.linalg.lstsq(A, b, rcond=None)
        center = sol[:2]
        radius = float(np.sqrt(max(0.0, sol[2] + center @ center)))
        residual = np.linalg.norm(pts - center, axis=1) - radius
        med = float(np.median(residual[keep]))
        mad = float(np.median(np.abs(residual[keep] - med))) + 1e-6
        new_keep = np.abs(residual - med) <= max(1.5, 3.0 * 1.4826 * mad)
        if int(new_keep.sum()) == int(keep.sum()):
            keep = new_keep
            break
        keep = new_keep
    residual = np.linalg.norm(pts - center, axis=1) - radius
    return center, radius, residual, keep


def profile_candidates(gray: np.ndarray, seed: dict[str, float]) -> dict[str, object]:
    small = cv2.resize(gray, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
    cx, cy, r0 = seed["cx"] * SCALE, seed["cy"] * SCALE, seed["R"] * SCALE
    blur = cv2.GaussianBlur(small, (0, 0), 1.5)
    ang = np.linspace(0.0, 2.0 * np.pi, NANG, endpoint=False, dtype=np.float32)
    rs = np.arange(max(8.0, 0.76 * r0), 1.025 * r0 + 0.01, 0.5, dtype=np.float32)
    xx = cx + rs[:, None] * np.cos(ang)[None, :]
    yy = cy + rs[:, None] * np.sin(ang)[None, :]
    prof = cv2.remap(blur, xx.astype(np.float32), yy.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    # 仅沿径向（矩阵第0维）平滑；OpenCV要求核尺寸为正奇数。
    prof = cv2.GaussianBlur(prof, (1, 7), sigmaX=0.0, sigmaY=1.0)
    grad = np.gradient(prof, rs, axis=0)

    inner = np.full(NANG, np.nan, dtype=float)
    outer = np.full(NANG, np.nan, dtype=float)
    contrast = np.full(NANG, np.nan, dtype=float)
    dark = np.full(NANG, np.nan, dtype=float)
    valid = np.zeros(NANG, dtype=bool)
    lo = int(np.searchsorted(rs, 0.79 * r0))
    hi = int(np.searchsorted(rs, 1.015 * r0))
    for j in range(NANG):
        p = prof[:, j]
        k0 = lo + int(np.argmin(p[lo:hi]))
        d0 = max(lo + 2, k0 - 7)
        d1 = min(hi - 2, k0 + 8)
        if d1 <= d0:
            continue
        valley = float(np.median(p[max(lo, k0 - 2):min(hi, k0 + 3)]))
        before = float(np.median(p[max(lo, k0 - 24):max(lo + 1, k0 - 8)]))
        after = float(np.median(p[min(hi - 1, k0 + 8):min(hi, k0 + 24)]))
        con = max(before, after) - valley
        # 黑带必须比两侧至少形成一个可见灰度台阶，避免被纹理孔洞吸走。
        if con < 10.0:
            continue
        kin0 = max(lo, k0 - 25)
        kin1 = min(k0 + 3, hi - 1)
        kout0 = max(k0 - 3, lo)
        kout1 = min(hi, k0 + 30)
        if kin1 <= kin0 or kout1 <= kout0:
            continue
        ki = kin0 + int(np.argmin(grad[kin0:kin1, j]))
        ko = kout0 + int(np.argmax(grad[kout0:kout1, j]))
        # 两条边必须确实围绕同一个暗带，且外缘在内缘之外。
        if not (ki < k0 < ko and rs[ko] - rs[ki] >= 2.0):
            continue
        if -float(grad[ki, j]) < 2.0 or float(grad[ko, j]) < 2.0:
            continue
        inner[j], outer[j] = float(rs[ki]), float(rs[ko])
        contrast[j], dark[j], valid[j] = con, valley, True

    result: dict[str, object] = {
        "small": small, "cx0": cx, "cy0": cy, "r0": r0, "ang": ang,
        "inner": inner, "outer": outer, "valid": valid,
        "contrast": contrast, "dark": dark,
    }
    for key in ("inner", "outer"):
        ok = np.isfinite(result[key]) & valid
        rr = np.asarray(result[key], dtype=float)
        if int(ok.sum()) < 30:
            result[f"{key}_fit"] = None
            continue
        pts = np.c_[cx + rr[ok] * np.cos(ang[ok]), cy + rr[ok] * np.sin(ang[ok])]
        c, r, res, keep = robust_circle(pts, np.array([cx, cy], dtype=float))
        kept_res = res[keep]
        result[f"{key}_fit"] = {
            "center": [float(c[0] / SCALE), float(c[1] / SCALE)],
            "R": float(r / SCALE),
            "p95": float(np.percentile(np.abs(kept_res) / SCALE, 95)) if len(kept_res) else float("nan"),
            "candidate_ratio": float(ok.mean()),
            "keep_ratio": float(keep.mean()),
            "points": pts,
            "res": res,
            "keep": keep,
        }
    return result

