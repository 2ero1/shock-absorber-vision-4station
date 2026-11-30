from __future__ import annotations

import argparse
import csv
import json
import math
import shutil
import sys
import time
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np


VERSION = "2026.08.03-multi-seed-center-v2"
IMAGE_EXTENSIONS = {".bmp", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}
ACTIVE_ALGORITHM = "auto"


@dataclass
class InnerCircleResult:
    ok: bool
    fail_reason: str = ""
    cx: float = 0.0
    cy: float = 0.0
    radius: float = 0.0
    major_axis_px: float = 0.0
    minor_axis_px: float = 0.0
    axis_ratio: float = 0.0
    ellipse_angle_deg: float = 0.0
    edge_point_count: int = 0
    edge_coverage: float = 0.0
    fit_rms_px: float = 0.0
    median_edge_strength: float = 0.0
    search_seed_x: float = 0.0
    search_seed_y: float = 0.0
    search_attempt_count: int = 0
    edge_points: np.ndarray = field(
        default_factory=lambda: np.empty((0, 2), dtype=np.float32)
    )


@dataclass
class OuterCircleResult:
    ok: bool
    fail_reason: str = ""
    cx: float = 0.0
    cy: float = 0.0
    radius: float = 0.0
    major_axis_px: float = 0.0
    minor_axis_px: float = 0.0
    axis_ratio: float = 0.0
    arc_coverage: float = 0.0
    fit_rms_px: float = 0.0
    candidate_count: int = 0
    inlier_count: int = 0
    contour_points: np.ndarray = field(
        default_factory=lambda: np.empty((0, 2), dtype=np.float32)
    )
    candidate_points: np.ndarray = field(
        default_factory=lambda: np.empty((0, 2), dtype=np.float32)
    )
    inlier_points: np.ndarray = field(
        default_factory=lambda: np.empty((0, 2), dtype=np.float32)
    )
    outlier_points: np.ndarray = field(
        default_factory=lambda: np.empty((0, 2), dtype=np.float32)
    )


def _script_dir() -> Path:
    return Path(__file__).resolve().parent


def _odd(value: int, minimum: int = 1) -> int:
    number = max(minimum, int(value))
    return number if number % 2 == 1 else number + 1


def _resolve_runtime_path(value: str | Path | None, base: Path) -> Path | None:
    if value is None:
        return None
    path = Path(value)
    return path.resolve() if path.is_absolute() else (base / path).resolve()


def read_image(path: str | Path) -> np.ndarray:
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"image not found: {source}")
    data = np.fromfile(str(source), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError(f"image decode failed: {source}")
    return image


def _write_image(path: str | Path, image: np.ndarray) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    suffix = target.suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}:
        raise ValueError(f"unsupported output image format: {suffix}")
    params: list[int] = []
    if suffix in {".jpg", ".jpeg"}:
        params = [cv2.IMWRITE_JPEG_QUALITY, 95]
    ok, buffer = cv2.imencode(suffix, image, params)
    if not ok:
        raise RuntimeError(f"image encode failed: {target}")
    buffer.tofile(str(target))
    if not target.is_file() or target.stat().st_size <= 0:
        raise RuntimeError(f"image write failed: {target}")
    return target


def _save_json(path: str | Path, value: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def _load_json(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"{label} does not exist: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{label} JSON error at line {exc.lineno}, column {exc.colno}"
        ) from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} root must be an object")
    return value


def _validate_outer_circle_config(config: dict[str, Any]) -> None:
    required = {
        "outer_expected_radius_px",
        "outer_radius_min_px",
        "outer_radius_max_px",
        "outer_center_prior_x_px",
        "outer_center_prior_y_px",
        "outer_max_center_offset_px",
        "outer_min_arc_coverage",
        "outer_max_axis_ratio",
        "outer_ransac_residual_px",
        "outer_ransac_iterations",
        "debug",
    }
    missing = sorted(required.difference(config))
    if missing:
        raise ValueError(f"outer_circle missing keys: {', '.join(missing)}")
    minimum = float(config["outer_radius_min_px"])
    expected = float(config["outer_expected_radius_px"])
    maximum = float(config["outer_radius_max_px"])
    if not minimum <= expected <= maximum:
        raise ValueError("outer_circle expected radius must be inside radius range")
    if float(config["outer_max_axis_ratio"]) < 1.0:
        raise ValueError("outer_circle.outer_max_axis_ratio must be >= 1")
    coverage = float(config["outer_min_arc_coverage"])
    if not 0.0 < coverage <= 1.0:
        raise ValueError("outer_circle.outer_min_arc_coverage must be in (0,1]")
    debug = config["debug"]
    if not isinstance(debug, dict) or "save_outer_debug_images" not in debug:
        raise ValueError(
            "outer_circle.debug.save_outer_debug_images is required"
        )


def _validate_configs(config1: dict[str, Any], config2: dict[str, Any]) -> None:
    required_config1 = {
        "input_path",
        "common",
        "outer_circle",
        "crop",
        "debug",
        "classifier",
    }
    required_config2 = {"input_path", "outer_circle"}
    if set(config1) != required_config1:
        extra = sorted(set(config1).difference(required_config1))
        missing = sorted(required_config1.difference(config1))
        raise ValueError(
            f"config1 keys invalid; missing={missing}, extra={extra}"
        )
    if set(config2) != required_config2:
        extra = sorted(set(config2).difference(required_config2))
        missing = sorted(required_config2.difference(config2))
        raise ValueError(
            f"config2 keys invalid; missing={missing}, extra={extra}"
        )
    common = config1["common"]
    for key in (
        "center_min_radius_px",
        "center_max_radius_px",
        "center_prior_x_px",
        "center_prior_y_px",
        "center_max_offset_from_prior_px",
        "radial_min_coverage",
    ):
        if key not in common:
            raise ValueError(f"config1.common.{key} is required")
    classifier = config1["classifier"]
    for key in (
        "expected_cover_type",
        "center_radius_threshold_px",
        "calibration_short_side_px",
    ):
        if key not in classifier:
            raise ValueError(f"config1.classifier.{key} is required")
    if str(classifier["expected_cover_type"]).lower() not in {"top1", "top2"}:
        raise ValueError(
            "config1.classifier.expected_cover_type must be top1 or top2"
        )
    crop = config1["crop"]
    if bool(crop.get("enabled", False)) is not True:
        raise ValueError("config1.crop.enabled must be true")
    size_px = int(crop.get("size_px", 0))
    if size_px <= 0 or size_px % 2 != 0:
        raise ValueError("config1.crop.size_px must be a positive even integer")
    if str(crop.get("format", "")).strip().lower() != "png":
        raise ValueError("config1.crop.format must be png")
    debug = config1["debug"]
    if "save_final_debug" not in debug:
        raise ValueError("config1.debug.save_final_debug is required")
    _validate_outer_circle_config(config1["outer_circle"])
    _validate_outer_circle_config(config2["outer_circle"])


def _load_same_dir_configs(
) -> tuple[dict[str, Any], dict[str, Any], Path, Path]:
    root = _script_dir()
    config1_path = root / "config1.json"
    config2_path = root / "config2.json"
    config1 = _load_json(config1_path, "config1")
    config2 = _load_json(config2_path, "config2")
    _validate_configs(config1, config2)
    return config1, config2, config1_path, config2_path


def radial_fit_bright_to_dark_ellipse(
    gray: np.ndarray,
    initial_center: tuple[float, float],
    radius_range: tuple[float, float],
    config: dict[str, Any],
) -> dict[str, Any]:
    if gray.ndim != 2:
        raise ValueError("RADIAL_CENTER_REQUIRES_GRAYSCALE")
    radius_min, radius_max = map(float, radius_range)
    if radius_max <= radius_min:
        raise ValueError("RADIAL_RADIUS_RANGE_INVALID")

    angle_count = max(90, int(config.get("radial_angle_samples", 720)))
    radius_count = max(
        64,
        int(
            config.get(
                "radial_radius_samples",
                round(radius_max - radius_min) + 1,
            )
        ),
    )
    blur_kernel = _odd(int(config.get("radial_blur_ksize", 9)), 3)
    blur_sigma = float(config.get("radial_blur_sigma", 2.0))
    smooth = cv2.GaussianBlur(
        gray,
        (blur_kernel, blur_kernel),
        blur_sigma,
    )
    angles = np.linspace(
        0.0,
        2.0 * math.pi,
        angle_count,
        endpoint=False,
        dtype=np.float32,
    )
    radii = np.linspace(
        radius_min,
        radius_max,
        radius_count,
        dtype=np.float32,
    )
    cosines = np.cos(angles)[:, None]
    sines = np.sin(angles)[:, None]
    minimum_strength = float(config.get("radial_min_edge_strength", 3.0))
    edge_mode = str(
        config.get("radial_edge_mode", "bright_to_dark")
    ).strip().lower()
    outer_min_offset = float(
        config.get("radial_outer_edge_min_offset_px", 8.0)
    )
    outer_max_offset = float(
        config.get("radial_outer_edge_max_offset_px", 35.0)
    )
    iterations = max(1, int(config.get("radial_fit_iterations", 2)))
    mad_scale = max(
        0.5,
        float(config.get("radial_outlier_mad_scale", 3.0)),
    )
    minimum_outlier = max(
        0.5,
        float(config.get("radial_min_outlier_px", 4.0)),
    )
    center = np.asarray(initial_center, dtype=np.float64)
    final: dict[str, Any] | None = None

    for _ in range(iterations):
        map_x = center[0] + cosines * radii[None, :]
        map_y = center[1] + sines * radii[None, :]
        samples = cv2.remap(
            smooth,
            map_x.astype(np.float32),
            map_y.astype(np.float32),
            cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REFLECT101,
        ).astype(np.float32)
        gradient = np.gradient(samples, radii, axis=1)
        inner_peak_index = np.argmin(gradient, axis=1)
        rows = np.arange(angle_count)
        step = float(radii[1] - radii[0])

        if edge_mode == "dark_band_outer":
            minimum_steps = max(
                1,
                int(round(outer_min_offset / max(step, 1e-6))),
            )
            maximum_steps = max(
                minimum_steps + 1,
                int(round(outer_max_offset / max(step, 1e-6))),
            )
            peak_index = np.full(angle_count, -1, dtype=np.int32)
            strengths = np.zeros(angle_count, dtype=np.float32)
            for row in rows:
                start = int(inner_peak_index[row]) + minimum_steps
                stop = min(
                    radius_count,
                    int(inner_peak_index[row]) + maximum_steps + 1,
                )
                if stop - start < 3:
                    continue
                local = gradient[row, start:stop]
                local_index = int(np.argmax(local))
                peak_index[row] = start + local_index
                strengths[row] = float(local[local_index])
            signed_gradient = gradient
        else:
            peak_index = inner_peak_index
            strengths = -gradient[rows, peak_index]
            signed_gradient = -gradient

        sub_index = peak_index.astype(np.float64)
        valid_peak = (peak_index > 0) & (peak_index < radius_count - 1)
        valid_rows = rows[valid_peak]
        indices = peak_index[valid_peak]
        previous = signed_gradient[valid_rows, indices - 1]
        current = signed_gradient[valid_rows, indices]
        following = signed_gradient[valid_rows, indices + 1]
        denominator = previous - 2.0 * current + following
        delta = np.zeros_like(current, dtype=np.float64)
        stable = np.abs(denominator) > 1e-6
        delta[stable] = (
            0.5
            * (previous[stable] - following[stable])
            / denominator[stable]
        )
        sub_index[valid_peak] += np.clip(delta, -0.5, 0.5)
        selected_radii = radius_min + sub_index * step
        valid = valid_peak & (strengths >= minimum_strength)
        points = np.column_stack(
            (
                center[0]
                + np.cos(angles.astype(np.float64)) * selected_radii,
                center[1]
                + np.sin(angles.astype(np.float64)) * selected_radii,
            )
        ).astype(np.float32)
        points = points[valid]
        point_angles = angles[valid]
        point_strengths = strengths[valid]
        if len(points) < 20:
            raise RuntimeError(f"RADIAL_EDGE_POINTS_TOO_FEW:{len(points)}")

        (ellipse_x, ellipse_y), (axis_1, axis_2), ellipse_angle = (
            cv2.fitEllipse(points.reshape(-1, 1, 2))
        )
        major = max(float(axis_1), float(axis_2))
        minor = min(float(axis_1), float(axis_2))
        normalized_angle = float(
            ellipse_angle + (90.0 if axis_1 < axis_2 else 0.0)
        ) % 180.0
        residual = _ellipse_residual(
            points,
            ellipse_x,
            ellipse_y,
            major,
            minor,
            normalized_angle,
        )
        median = float(np.median(residual))
        mad = float(np.median(np.abs(residual - median)))
        limit = max(
            minimum_outlier,
            median + mad_scale * 1.4826 * mad,
        )
        inliers = residual <= limit
        inlier_points = points[inliers]
        inlier_angles = point_angles[inliers]
        inlier_strengths = point_strengths[inliers]
        if len(inlier_points) < 20:
            raise RuntimeError(
                f"RADIAL_INLIERS_TOO_FEW:{len(inlier_points)}"
            )

        (ellipse_x, ellipse_y), (axis_1, axis_2), ellipse_angle = (
            cv2.fitEllipse(inlier_points.reshape(-1, 1, 2))
        )
        major = max(float(axis_1), float(axis_2))
        minor = min(float(axis_1), float(axis_2))
        normalized_angle = float(
            ellipse_angle + (90.0 if axis_1 < axis_2 else 0.0)
        ) % 180.0
        residual = _ellipse_residual(
            inlier_points,
            ellipse_x,
            ellipse_y,
            major,
            minor,
            normalized_angle,
        )
        final = {
            "center_x": float(ellipse_x),
            "center_y": float(ellipse_y),
            "major_axis_px": major,
            "minor_axis_px": minor,
            "axis_ratio": major / max(minor, 1e-6),
            "equivalent_radius_px": 0.25 * (major + minor),
            "ellipse_angle_deg": normalized_angle,
            "edge_point_count": int(len(inlier_points)),
            "edge_coverage": float(len(inlier_angles) / angle_count),
            "fit_rms_px": float(np.sqrt(np.mean(residual**2))),
            "median_edge_strength": float(np.median(inlier_strengths)),
            "_edge_points": inlier_points,
        }
        center = np.asarray([ellipse_x, ellipse_y], dtype=np.float64)

    assert final is not None
    prior_offset = float(
        np.linalg.norm(center - np.asarray(initial_center, dtype=np.float64))
    )
    if prior_offset > float(
        config.get("center_max_offset_from_prior_px", 80.0)
    ):
        raise RuntimeError(
            f"RADIAL_CENTER_OFFSET_TOO_LARGE:{prior_offset:.2f}"
        )
    maximum_axis_ratio = float(
        config.get(
            "center_fit_max_axis_ratio",
            config.get("fit_max_axis_ratio", 1.05),
        )
    )
    if final["axis_ratio"] > maximum_axis_ratio:
        raise RuntimeError(
            f"RADIAL_CENTER_AXIS_RATIO_TOO_LARGE:"
            f"{final['axis_ratio']:.4f}"
        )
    minimum_points = int(config.get("radial_min_edge_points", 500))
    if final["edge_point_count"] < minimum_points:
        raise RuntimeError(
            f"RADIAL_EDGE_POINTS_TOO_FEW:{final['edge_point_count']}"
        )
    minimum_coverage = float(config.get("radial_min_coverage", 0.85))
    if final["edge_coverage"] < minimum_coverage:
        raise RuntimeError(
            f"RADIAL_EDGE_COVERAGE_TOO_LOW:"
            f"{final['edge_coverage']:.4f}"
        )
    maximum_rms = float(config.get("radial_max_fit_rms_px", 12.0))
    if final["fit_rms_px"] > maximum_rms:
        raise RuntimeError(
            f"RADIAL_FIT_RMS_TOO_LARGE:{final['fit_rms_px']:.3f}"
        )
    return final


def _ellipse_residual(
    points: np.ndarray,
    center_x: float,
    center_y: float,
    major: float,
    minor: float,
    angle_deg: float,
) -> np.ndarray:
    theta = math.radians(angle_deg)
    cosine = math.cos(theta)
    sine = math.sin(theta)
    dx = points[:, 0].astype(np.float64) - float(center_x)
    dy = points[:, 1].astype(np.float64) - float(center_y)
    rotated_x = dx * cosine + dy * sine
    rotated_y = -dx * sine + dy * cosine
    axis_a = max(major * 0.5, 1e-6)
    axis_b = max(minor * 0.5, 1e-6)
    normalized = np.sqrt(
        (rotated_x / axis_a) ** 2 + (rotated_y / axis_b) ** 2
    )
    return np.abs(normalized - 1.0) * (0.5 * (axis_a + axis_b))


def detect_inner_circle(
    gray: np.ndarray,
    config: dict[str, Any],
) -> InnerCircleResult:
    blur_kernel = int(config.get("blur_kernel", 5))
    if blur_kernel > 1:
        processed = cv2.GaussianBlur(
            gray,
            (_odd(blur_kernel, 3), _odd(blur_kernel, 3)),
            0,
        )
    else:
        processed = gray
    prior = (
        float(config.get("center_prior_x_px", gray.shape[1] * 0.5)),
        float(config.get("center_prior_y_px", gray.shape[0] * 0.5)),
    )
    global_offset_limit = float(
        config.get("center_max_offset_from_prior_px", 80.0)
    )
    seed_step = max(1.0, float(config.get("radial_seed_search_step_px", 40.0)))
    seed_rings = max(0, int(config.get("radial_seed_search_rings", 0)))
    seed_fit_limit = max(
        seed_step,
        float(
            config.get(
                "radial_seed_max_fit_offset_px",
                global_offset_limit,
            )
        ),
    )
    radius_range = (
        float(config["center_min_radius_px"]),
        float(config["center_max_radius_px"]),
    )
    attempts = 0
    errors: list[str] = []
    fit: dict[str, Any] | None = None
    selected_seed = prior

    for ring in range(seed_rings + 1):
        offsets = (
            [(0, 0)]
            if ring == 0
            else [
                (dx, dy)
                for dx in range(-ring, ring + 1)
                for dy in range(-ring, ring + 1)
                if max(abs(dx), abs(dy)) == ring
            ]
        )
        valid: list[tuple[dict[str, Any], tuple[float, float]]] = []
        for dx, dy in offsets:
            seed = (
                prior[0] + dx * seed_step,
                prior[1] + dy * seed_step,
            )
            attempts += 1
            trial_config = dict(config)
            trial_config["center_max_offset_from_prior_px"] = seed_fit_limit
            try:
                candidate = radial_fit_bright_to_dark_ellipse(
                    processed,
                    seed,
                    radius_range,
                    trial_config,
                )
            except Exception as exc:
                errors.append(f"seed=({seed[0]:.0f},{seed[1]:.0f}):{exc}")
                continue
            global_offset = math.hypot(
                float(candidate["center_x"]) - prior[0],
                float(candidate["center_y"]) - prior[1],
            )
            if global_offset > global_offset_limit:
                errors.append(
                    f"seed=({seed[0]:.0f},{seed[1]:.0f}):"
                    f"RADIAL_GLOBAL_CENTER_OFFSET_TOO_LARGE:{global_offset:.2f}"
                )
                continue
            valid.append((candidate, seed))

        if valid:
            valid.sort(
                key=lambda item: (
                    float(item[0]["axis_ratio"]),
                    float(item[0]["fit_rms_px"]),
                    -float(item[0]["edge_coverage"]),
                    -float(item[0]["median_edge_strength"]),
                )
            )
            fit, selected_seed = valid[0]
            break

    if fit is None:
        error_tail = " | ".join(errors[-3:]) if errors else "no fit result"
        return InnerCircleResult(
            False,
            fail_reason=(
                f"RADIAL_MULTI_SEED_FAILED:attempts={attempts};"
                f"last_errors={error_tail}"
            ),
            search_attempt_count=attempts,
        )
    return InnerCircleResult(
        ok=True,
        cx=float(fit["center_x"]),
        cy=float(fit["center_y"]),
        radius=float(fit["equivalent_radius_px"]),
        major_axis_px=float(fit["major_axis_px"]),
        minor_axis_px=float(fit["minor_axis_px"]),
        axis_ratio=float(fit["axis_ratio"]),
        ellipse_angle_deg=float(fit["ellipse_angle_deg"]),
        edge_point_count=int(fit["edge_point_count"]),
        edge_coverage=float(fit["edge_coverage"]),
        fit_rms_px=float(fit["fit_rms_px"]),
        median_edge_strength=float(fit["median_edge_strength"]),
        search_seed_x=float(selected_seed[0]),
        search_seed_y=float(selected_seed[1]),
        search_attempt_count=attempts,
        edge_points=np.asarray(fit["_edge_points"], dtype=np.float32),
    )


def _outer_circle_from_three_points(
    points: np.ndarray,
) -> tuple[float, float, float] | None:
    first, second, third = points.astype(np.float64)
    matrix = np.asarray(
        [
            [2.0 * (second[0] - first[0]), 2.0 * (second[1] - first[1])],
            [2.0 * (third[0] - first[0]), 2.0 * (third[1] - first[1])],
        ],
        dtype=np.float64,
    )
    vector = np.asarray(
        [
            second[0] ** 2
            + second[1] ** 2
            - first[0] ** 2
            - first[1] ** 2,
            third[0] ** 2
            + third[1] ** 2
            - first[0] ** 2
            - first[1] ** 2,
        ],
        dtype=np.float64,
    )
    if abs(float(np.linalg.det(matrix))) < 1e-8:
        return None
    center = np.linalg.solve(matrix, vector)
    radius = float(np.hypot(*(first - center)))
    if not np.all(np.isfinite(center)) or not math.isfinite(radius):
        return None
    return float(center[0]), float(center[1]), radius


def _outer_least_squares_circle(
    points: np.ndarray,
) -> tuple[float, float, float] | None:
    if points.shape[0] < 3:
        return None
    data = points.astype(np.float64)
    design = np.column_stack(
        (2.0 * data[:, 0], 2.0 * data[:, 1], np.ones(data.shape[0]))
    )
    target = data[:, 0] ** 2 + data[:, 1] ** 2
    try:
        solution, _, _, _ = np.linalg.lstsq(design, target, rcond=None)
    except np.linalg.LinAlgError:
        return None
    center_x, center_y, constant = map(float, solution)
    squared_radius = constant + center_x**2 + center_y**2
    if squared_radius <= 0.0:
        return None
    radius = math.sqrt(squared_radius)
    if not all(map(math.isfinite, (center_x, center_y, radius))):
        return None
    return center_x, center_y, radius


def _outer_radial_candidates(
    gray: np.ndarray,
    config: dict[str, Any],
    origin: tuple[float, float],
) -> tuple[np.ndarray, np.ndarray]:
    blur_kernel = _odd(
        int(config.get("outer_radial_blur_ksize", 7)),
        1,
    )
    blurred = cv2.GaussianBlur(
        gray,
        (blur_kernel, blur_kernel),
        float(config.get("outer_radial_blur_sigma", 1.5)),
    )
    angle_count = max(90, int(config.get("outer_angle_samples", 720)))
    radius_count = max(21, int(config.get("outer_radius_samples", 241)))
    angles = np.linspace(
        0.0,
        2.0 * math.pi,
        angle_count,
        endpoint=False,
        dtype=np.float32,
    )
    radii = np.linspace(
        float(config["outer_radius_min_px"]),
        float(config["outer_radius_max_px"]),
        radius_count,
        dtype=np.float32,
    )
    map_x = (
        float(origin[0]) + np.cos(angles)[:, None] * radii[None, :]
    ).astype(np.float32)
    map_y = (
        float(origin[1]) + np.sin(angles)[:, None] * radii[None, :]
    ).astype(np.float32)
    profiles = cv2.remap(
        blurred,
        map_x,
        map_y,
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    ).astype(np.float32)
    gradients = np.gradient(profiles, radii, axis=1)
    minimum_strength = float(config.get("outer_min_edge_strength", 2.0))
    per_angle = max(1, int(config.get("outer_candidates_per_angle", 2)))
    radius_step = float(radii[1] - radii[0])
    separation_samples = max(
        1,
        int(
            round(
                float(config.get("outer_candidate_separation_px", 2.0))
                / max(radius_step, 1e-6)
            )
        ),
    )
    points: list[tuple[float, float]] = []
    angle_bins: list[int] = []
    for angle_index in range(angle_count):
        row = gradients[angle_index]
        local = (
            np.flatnonzero(
                (row[1:-1] >= row[:-2])
                & (row[1:-1] >= row[2:])
                & (row[1:-1] >= minimum_strength)
            )
            + 1
        )
        if local.size == 0:
            continue
        ranked = local[np.argsort(row[local])[::-1]]
        selected: list[int] = []
        for radius_index in ranked:
            if all(
                abs(int(radius_index) - previous) >= separation_samples
                for previous in selected
            ):
                selected.append(int(radius_index))
            if len(selected) >= per_angle:
                break
        for radius_index in selected:
            radius = float(radii[radius_index])
            points.append(
                (
                    float(origin[0])
                    + math.cos(float(angles[angle_index])) * radius,
                    float(origin[1])
                    + math.sin(float(angles[angle_index])) * radius,
                )
            )
            angle_bins.append(angle_index)
    return (
        np.asarray(points, dtype=np.float32).reshape(-1, 2),
        np.asarray(angle_bins, dtype=np.int32),
    )


def detect_outer_circle(
    gray: np.ndarray,
    config: dict[str, Any],
    search_center: tuple[float, float] | None = None,
) -> OuterCircleResult:
    _validate_outer_circle_config(config)
    if gray.ndim != 2:
        return OuterCircleResult(
            ok=False,
            fail_reason="outer detector requires grayscale image",
        )
    station_prior = (
        float(config["outer_center_prior_x_px"]),
        float(config["outer_center_prior_y_px"]),
    )
    origin = (
        station_prior
        if search_center is None
        else (float(search_center[0]), float(search_center[1]))
    )
    if (
        math.hypot(
            origin[0] - station_prior[0],
            origin[1] - station_prior[1],
        )
        > float(config["outer_max_center_offset_px"])
    ):
        origin = station_prior

    candidates, angle_bins = _outer_radial_candidates(
        gray,
        config,
        origin,
    )
    contour_points = candidates.copy()
    if candidates.shape[0] < 6:
        return OuterCircleResult(
            ok=False,
            fail_reason="outer radial edge candidates are insufficient",
            contour_points=contour_points,
            candidate_points=candidates,
            candidate_count=int(candidates.shape[0]),
        )

    expected_radius = float(config["outer_expected_radius_px"])
    minimum_radius = float(config["outer_radius_min_px"])
    maximum_radius = float(config["outer_radius_max_px"])
    maximum_offset = float(config["outer_max_center_offset_px"])
    residual_limit = float(config["outer_ransac_residual_px"])
    iterations = max(1, int(config["outer_ransac_iterations"]))
    rng = np.random.default_rng(
        int(config.get("outer_random_seed", 20260717))
    )
    best_model: tuple[float, float, float] | None = None
    best_inliers: np.ndarray | None = None
    best_score: tuple[int, int, float, float] | None = None
    for _ in range(iterations):
        sample_indices = rng.choice(
            candidates.shape[0],
            size=3,
            replace=False,
        )
        model = _outer_circle_from_three_points(candidates[sample_indices])
        if model is None:
            continue
        center_x, center_y, radius = model
        if not minimum_radius <= radius <= maximum_radius:
            continue
        if (
            math.hypot(
                center_x - station_prior[0],
                center_y - station_prior[1],
            )
            > maximum_offset
        ):
            continue
        residuals = np.abs(
            np.hypot(
                candidates[:, 0] - center_x,
                candidates[:, 1] - center_y,
            )
            - radius
        )
        inliers = residuals <= residual_limit
        count = int(np.count_nonzero(inliers))
        if count < 3:
            continue
        unique_angles = int(np.unique(angle_bins[inliers]).size)
        median_residual = float(np.median(residuals[inliers]))
        score = (
            unique_angles,
            count,
            -abs(radius - expected_radius),
            -median_residual,
        )
        if best_score is None or score > best_score:
            best_score = score
            best_model = model
            best_inliers = inliers

    if best_model is None or best_inliers is None:
        return OuterCircleResult(
            ok=False,
            fail_reason="outer RANSAC found no valid circle",
            contour_points=contour_points,
            candidate_points=candidates,
            candidate_count=int(candidates.shape[0]),
        )

    model = best_model
    refine_limit = float(
        config.get("outer_refine_residual_px", residual_limit)
    )
    inliers = best_inliers.copy()
    for _ in range(4):
        refined = _outer_least_squares_circle(candidates[inliers])
        if refined is None:
            break
        model = refined
        residuals = np.abs(
            np.hypot(
                candidates[:, 0] - model[0],
                candidates[:, 1] - model[1],
            )
            - model[2]
        )
        median = (
            float(np.median(residuals[inliers]))
            if np.any(inliers)
            else 0.0
        )
        mad = (
            float(np.median(np.abs(residuals[inliers] - median)))
            if np.any(inliers)
            else 0.0
        )
        mad_limit = median + 3.0 * 1.4826 * mad
        active_limit = min(
            refine_limit,
            max(float(config["outer_ransac_residual_px"]), mad_limit),
        )
        updated = residuals <= active_limit
        if np.array_equal(updated, inliers):
            inliers = updated
            break
        inliers = updated

    center_x, center_y, radius = model
    residuals = np.abs(
        np.hypot(
            candidates[:, 0] - center_x,
            candidates[:, 1] - center_y,
        )
        - radius
    )
    inlier_points = candidates[inliers]
    outlier_points = candidates[~inliers]
    angle_count = max(90, int(config.get("outer_angle_samples", 720)))
    coverage = float(
        np.unique(angle_bins[inliers]).size / max(1, angle_count)
    )
    rms = (
        float(math.sqrt(np.mean(residuals[inliers] ** 2)))
        if np.any(inliers)
        else float("inf")
    )
    major = minor = 2.0 * radius
    axis_ratio = 1.0
    if inlier_points.shape[0] >= 5:
        try:
            ellipse = cv2.fitEllipseAMS(
                inlier_points.reshape(-1, 1, 2).astype(np.float32)
            )
            axis_a = float(ellipse[1][0])
            axis_b = float(ellipse[1][1])
            major, minor = max(axis_a, axis_b), min(axis_a, axis_b)
            if minor > 1e-6:
                axis_ratio = major / minor
        except cv2.error:
            pass

    failures: list[str] = []
    if not minimum_radius <= radius <= maximum_radius:
        failures.append("radius out of range")
    if (
        math.hypot(
            center_x - station_prior[0],
            center_y - station_prior[1],
        )
        > maximum_offset
    ):
        failures.append("center offset too large")
    if coverage < float(config["outer_min_arc_coverage"]):
        failures.append("arc coverage too low")
    if axis_ratio > float(config["outer_max_axis_ratio"]):
        failures.append("axis ratio too large")
    if rms > float(config.get("outer_max_fit_rms_px", 3.0)):
        failures.append("fit RMS too large")

    return OuterCircleResult(
        ok=not failures,
        fail_reason="; ".join(failures),
        cx=float(center_x),
        cy=float(center_y),
        radius=float(radius),
        major_axis_px=float(major),
        minor_axis_px=float(minor),
        axis_ratio=float(axis_ratio),
        arc_coverage=float(coverage),
        fit_rms_px=float(rms),
        candidate_count=int(candidates.shape[0]),
        inlier_count=int(inlier_points.shape[0]),
        contour_points=contour_points,
        candidate_points=candidates,
        inlier_points=inlier_points,
        outlier_points=outlier_points,
    )


def _classify_from_center_radius(
    center_radius_px: float,
    image_shape: tuple[int, ...],
    classifier: dict[str, Any],
) -> tuple[str, str, str, dict[str, float]]:
    radius = float(center_radius_px)
    short_side = float(min(image_shape[:2]))
    calibration_short_side = float(
        classifier.get("calibration_short_side_px", short_side)
    )
    configured_threshold = float(
        classifier["center_radius_threshold_px"]
    )
    scale = short_side / max(calibration_short_side, 1.0)
    threshold = configured_threshold * scale
    margin = float(classifier.get("confident_margin_px", 20.0)) * scale
    delta = radius - threshold
    cover_type = "top2" if delta >= 0.0 else "top1"
    status = "confident" if abs(delta) >= margin else "low_confidence"
    reason = (
        f"inner-hole radius {radius:.1f}px "
        f"{'>=' if delta >= 0.0 else '<'} split {threshold:.1f}px; "
        f"delta={delta:+.1f}px"
    )
    evidence = {
        "center_radius_px": radius,
        "center_radius_ratio": radius / max(short_side, 1.0),
        "threshold_px": threshold,
        "threshold_ratio": threshold / max(short_side, 1.0),
        "distance_to_threshold_px": abs(delta),
    }
    return cover_type, status, reason, evidence


def classify_image(
    gray: np.ndarray,
    config1: dict[str, Any],
) -> tuple[str, str, str, dict[str, Any]]:
    inner = detect_inner_circle(gray, config1["common"])
    if not inner.ok:
        raise RuntimeError(
            inner.fail_reason or "CENTER_NOT_FOUND_FOR_CLASSIFICATION"
        )
    cover_type, status, reason, evidence = _classify_from_center_radius(
        inner.radius,
        gray.shape,
        config1["classifier"],
    )
    evidence.update(
        {
            "center_x": float(inner.cx),
            "center_y": float(inner.cy),
            "center_major_axis_px": float(inner.major_axis_px),
            "center_minor_axis_px": float(inner.minor_axis_px),
            "center_axis_ratio": float(inner.axis_ratio),
            "center_ellipse_angle_deg": float(inner.ellipse_angle_deg),
            "center_edge_point_count": int(inner.edge_point_count),
            "center_edge_coverage": float(inner.edge_coverage),
            "center_fit_rms_px": float(inner.fit_rms_px),
            "center_median_edge_strength": float(
                inner.median_edge_strength
            ),
            "center_search_seed_x": float(inner.search_seed_x),
            "center_search_seed_y": float(inner.search_seed_y),
            "center_search_attempt_count": int(inner.search_attempt_count),
        }
    )
    return cover_type, status, reason, evidence


def _outer_circle_public(
    result: OuterCircleResult | None,
) -> dict[str, Any] | None:
    if result is None:
        return None
    return {
        "ok": bool(result.ok),
        "center_x": float(result.cx),
        "center_y": float(result.cy),
        "radius_px": float(result.radius),
        "major_axis_px": float(result.major_axis_px),
        "minor_axis_px": float(result.minor_axis_px),
        "axis_ratio": float(result.axis_ratio),
        "arc_coverage": float(result.arc_coverage),
        "fit_rms_px": float(result.fit_rms_px),
        "candidate_count": int(result.candidate_count),
        "inlier_count": int(result.inlier_count),
        "method": "radial_edge_ransac",
        "fail_reason": str(result.fail_reason),
    }


def crop_cover_image(
    image: np.ndarray,
    center: tuple[float, float],
    size_px: int,
) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    height, width = image.shape[:2]
    half = int(size_px) // 2
    center_x = int(round(float(center[0])))
    center_y = int(round(float(center[1])))
    x0 = center_x - half
    y0 = center_y - half
    x1 = x0 + int(size_px)
    y1 = y0 + int(size_px)
    if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
        raise RuntimeError(
            f"COVER_CROP_OUT_OF_BOUNDS:"
            f"[{x0},{y0},{x1},{y1}] image={width}x{height}"
        )
    crop = image[y0:y1, x0:x1].copy()
    if crop.shape[:2] != (size_px, size_px):
        raise RuntimeError(
            f"COVER_CROP_SIZE_INVALID:{crop.shape[1]}x{crop.shape[0]}"
        )
    return crop, (x0, y0, x1, y1)


def _save_outer_debug_images(
    image: np.ndarray,
    result: OuterCircleResult,
    config: dict[str, Any],
    output_dir: Path,
    prefix: str,
) -> dict[str, str]:
    debug = config["debug"]
    if not bool(debug.get("save_outer_debug_images", False)):
        return {}
    output_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}
    if bool(debug.get("save_outer_contour_points", True)):
        canvas = image.copy()
        for point in result.contour_points.astype(np.int32):
            cv2.circle(
                canvas,
                (int(point[0]), int(point[1])),
                1,
                (255, 255, 255),
                -1,
            )
        path = _write_image(
            output_dir / f"{prefix}_outer_contour_points.png",
            canvas,
        )
        paths["outer_contour_points"] = str(path)
    if bool(debug.get("save_outer_fit_inliers", True)):
        canvas = image.copy()
        for point in result.outlier_points.astype(np.int32):
            cv2.circle(
                canvas,
                (int(point[0]), int(point[1])),
                1,
                (0, 0, 255),
                -1,
            )
        for point in result.inlier_points.astype(np.int32):
            cv2.circle(
                canvas,
                (int(point[0]), int(point[1])),
                1,
                (0, 255, 0),
                -1,
            )
        path = _write_image(
            output_dir / f"{prefix}_outer_fit_inliers.png",
            canvas,
        )
        paths["outer_fit_inliers"] = str(path)
    return paths


def render_final_debug(
    image: np.ndarray,
    detected_cover_type: str,
    expected_cover_type: str,
    classification_status: str,
    classification_reason: str,
    classification_evidence: dict[str, Any],
    outer: OuterCircleResult | None,
    judgement: str,
    ng_reason: str,
) -> np.ndarray:
    canvas = image.copy()
    if outer is not None and outer.ok:
        center = (int(round(outer.cx)), int(round(outer.cy)))
        cv2.circle(
            canvas,
            center,
            int(round(outer.radius)),
            (255, 0, 255),
            3,
            cv2.LINE_AA,
        )
        cv2.drawMarker(
            canvas,
            center,
            (0, 0, 255),
            cv2.MARKER_CROSS,
            32,
            3,
            cv2.LINE_AA,
        )

    lines = [
        f"expected={expected_cover_type} detected={detected_cover_type or 'none'}",
        f"classification={classification_status}: {classification_reason}",
    ]
    if classification_evidence:
        lines.append(
            "inner_center="
            f"({float(classification_evidence.get('center_x', 0.0)):.1f},"
            f"{float(classification_evidence.get('center_y', 0.0)):.1f}) "
            f"radius={float(classification_evidence.get('center_radius_px', 0.0)):.1f} "
            f"coverage={float(classification_evidence.get('center_edge_coverage', 0.0)):.3f}"
        )
    if outer is not None:
        lines.append(
            "outer="
            f"({outer.cx:.1f},{outer.cy:.1f}) "
            f"radius={outer.radius:.1f} "
            f"coverage={outer.arc_coverage:.3f} "
            f"rms={outer.fit_rms_px:.2f}"
        )
    lines.append(
        f"result={judgement}"
        + (f" reason={ng_reason}" if ng_reason else "")
    )

    font = cv2.FONT_HERSHEY_SIMPLEX
    font_scale = 0.65
    thickness = 2
    line_height = 34
    text_width = max(
        cv2.getTextSize(line, font, font_scale, thickness)[0][0]
        for line in lines
    )
    box_height = 18 + line_height * len(lines)
    overlay = canvas.copy()
    cv2.rectangle(
        overlay,
        (0, 0),
        (text_width + 24, box_height),
        (0, 0, 0),
        -1,
    )
    cv2.addWeighted(overlay, 0.65, canvas, 0.35, 0, canvas)
    for index, line in enumerate(lines):
        color = (
            (0, 255, 0)
            if line.startswith("result=OK")
            else (255, 255, 255)
        )
        if line.startswith("result=NG"):
            color = (0, 0, 255)
        cv2.putText(
            canvas,
            line,
            (12, 28 + index * line_height),
            font,
            font_scale,
            color,
            thickness,
            cv2.LINE_AA,
        )
    return canvas


def _safe_stem(path: str | Path) -> str:
    stem = Path(path).stem.strip()
    return stem or "image"


def _expected_cover_type(
    classifier: dict[str, Any],
    override: str | None,
) -> str:
    value = str(
        override
        if override is not None
        else classifier["expected_cover_type"]
    ).strip().lower()
    if value not in {"top1", "top2"}:
        raise ValueError("expected_cover_type must be top1 or top2")
    return value


def process_auto_image(
    image_path: str,
    config1: dict[str, Any],
    config2: dict[str, Any],
    output_root: Path,
    expected_cover_type: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    image = read_image(image_path)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    expected = _expected_cover_type(
        config1["classifier"],
        expected_cover_type,
    )
    detected = ""
    classification_status = "forced_low_confidence"
    classification_reason = ""
    classification_error = ""
    classification_evidence: dict[str, Any] = {}
    outer: OuterCircleResult | None = None
    outer_debug_paths: dict[str, str] = {}
    cover_crop_path: str | None = None
    cover_crop_bounds: list[int] | None = None
    cover_crop_size: list[int] | None = None
    selected_debug: str | None = None
    ng_reason = ""
    detection_skipped = True

    classification_started = time.perf_counter()
    try:
        (
            detected,
            classification_status,
            classification_reason,
            classification_evidence,
        ) = classify_image(gray, config1)
    except Exception as exc:
        classification_error = str(exc)
        classification_reason = (
            f"inner-hole classification failed: {classification_error}"
        )
        ng_reason = "inner_classification_failed"
    classification_ms = (time.perf_counter() - classification_started) * 1000

    if not ng_reason and detected != expected:
        ng_reason = "cover_type_mismatch"
        classification_reason += f"; expected {expected}"

    routed_type = detected if detected in {"top1", "top2"} else expected
    class_root = output_root / routed_type
    debug_dir = class_root / "debug"
    results_dir = class_root / "results"
    stem = _safe_stem(image_path)

    outer_ms = 0.0
    crop_ms = 0.0
    if not ng_reason:
        detection_skipped = False
        outer_started = time.perf_counter()
        outer_config = (
            config1["outer_circle"]
            if detected == "top1"
            else config2["outer_circle"]
        )
        outer = detect_outer_circle(
            gray,
            outer_config,
            search_center=(
                float(classification_evidence["center_x"]),
                float(classification_evidence["center_y"]),
            ),
        )
        outer_ms = (time.perf_counter() - outer_started) * 1000
        if not outer.ok:
            ng_reason = "outer_circle_not_found"
        else:
            outer_debug_paths = _save_outer_debug_images(
                image,
                outer,
                outer_config,
                debug_dir,
                stem,
            )

    if not ng_reason and outer is not None and outer.ok:
        crop_started = time.perf_counter()
        crop_config = config1["crop"]
        try:
            crop, bounds = crop_cover_image(
                image,
                (outer.cx, outer.cy),
                int(crop_config["size_px"]),
            )
            suffix = str(
                crop_config.get("filename_suffix", "_cover")
            )
            crop_target = (
                class_root
                / "crops"
                / f"{stem}{suffix}.{str(crop_config['format']).lower()}"
            )
            cover_crop_path = str(_write_image(crop_target, crop))
            cover_crop_bounds = [int(value) for value in bounds]
            cover_crop_size = [int(crop.shape[1]), int(crop.shape[0])]
        except Exception as exc:
            ng_reason = "cover_crop_failed"
            classification_reason += f"; crop failed: {exc}"
        crop_ms = (time.perf_counter() - crop_started) * 1000

    is_ok = not ng_reason
    judgement = "OK" if is_ok else "NG"
    if bool(config1["debug"].get("save_final_debug", True)):
        debug_image = render_final_debug(
            image,
            detected,
            expected,
            classification_status,
            classification_reason,
            classification_evidence,
            outer,
            judgement,
            ng_reason,
        )
        selected_debug = str(
            _write_image(
                debug_dir / f"{stem}_final_debug.jpg",
                debug_image,
            )
        )

    outer_public = _outer_circle_public(outer)
    center_px = (
        [float(outer.cx), float(outer.cy)]
        if outer is not None and outer.ok
        else None
    )
    message = (
        "classification, outer circle, and crop succeeded"
        if is_ok
        else classification_reason
    )
    if ng_reason == "outer_circle_not_found" and outer is not None:
        message = outer.fail_reason or ng_reason
    elif ng_reason == "cover_type_mismatch":
        message = f"detected {detected}, expected {expected}"

    selected_result = {
        "ok": bool(is_ok),
        "algorithm": routed_type,
        "cover_type": detected or None,
        "message": message,
        "center_source": "outer_circle",
        "center_px": center_px,
        "outer_circle": outer_public,
        "cover_crop_path": cover_crop_path,
        "cover_crop_size_px": cover_crop_size,
        "angle_deg": None,
        "angle_mod_60_deg": None,
        "angle_cw_from_vertical_signed_deg": None,
        "angle_cw_from_vertical_360_deg": None,
        "period_delta_angle_deg": None,
        "rotate_to_target_angle_deg": None,
        "detection_status": "OK" if is_ok else "FAIL",
        "failure_reason": "" if is_ok else message,
        "debug_image": selected_debug,
    }
    result = {
        "image_name": Path(image_path).name,
        "image_path": str(Path(image_path)),
        "output_folder": str(class_root),
        "expected_cover_type": expected,
        "detected_cover_type": detected,
        "judgement": judgement,
        "is_ok": bool(is_ok),
        "ng_reason": ng_reason,
        "detection_skipped": bool(detection_skipped),
        "classification_status": classification_status,
        "classification_reason": classification_reason,
        "classification_method": "center_radius",
        "classification_evidence": classification_evidence,
        "classification_error": classification_error,
        "center_source": "outer_circle",
        "outer_circle": outer_public,
        "outer_debug_paths": outer_debug_paths,
        "cover_crop_path": cover_crop_path,
        "cover_crop_size_px": cover_crop_size,
        "cover_crop_bounds_px": cover_crop_bounds,
        "selected_debug": selected_debug,
        "selected_result": selected_result,
        "timings_ms": {
            "classification": round(classification_ms, 1),
            "outer_circle": round(outer_ms, 1),
            "cover_crop": round(crop_ms, 1),
            "total": round((time.perf_counter() - started) * 1000, 1),
        },
    }
    _save_json(results_dir / f"{stem}_result.json", result)
    return result


def _iter_input_images(input_path: str | Path) -> list[Path]:
    source = Path(input_path)
    if source.is_file():
        if source.suffix.lower() not in IMAGE_EXTENSIONS:
            raise ValueError(f"unsupported image file: {source}")
        return [source.resolve()]
    if not source.is_dir():
        raise FileNotFoundError(f"input does not exist: {source}")
    images = sorted(
        path.resolve()
        for path in source.iterdir()
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    )
    if not images:
        raise ValueError(f"input folder contains no supported images: {source}")
    return images


def _write_results_csv(path: Path, results: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "image_name",
        "expected_cover_type",
        "detected_cover_type",
        "judgement",
        "ng_reason",
        "classification_status",
        "inner_radius_px",
        "outer_center_x",
        "outer_center_y",
        "outer_radius_px",
        "cover_crop_path",
        "selected_debug",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for result in results:
            evidence = result.get("classification_evidence") or {}
            outer = result.get("outer_circle") or {}
            writer.writerow(
                {
                    "image_name": result.get("image_name"),
                    "expected_cover_type": result.get(
                        "expected_cover_type"
                    ),
                    "detected_cover_type": result.get(
                        "detected_cover_type"
                    ),
                    "judgement": result.get("judgement"),
                    "ng_reason": result.get("ng_reason"),
                    "classification_status": result.get(
                        "classification_status"
                    ),
                    "inner_radius_px": evidence.get("center_radius_px"),
                    "outer_center_x": outer.get("center_x"),
                    "outer_center_y": outer.get("center_y"),
                    "outer_radius_px": outer.get("radius_px"),
                    "cover_crop_path": result.get("cover_crop_path"),
                    "selected_debug": result.get("selected_debug"),
                }
            )


def run_auto(
    input_path: str,
    output_dir: str | None = None,
    save_trial_debug: bool = False,
    expected_cover_type: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    del save_trial_debug
    output_root = (
        _resolve_runtime_path(output_dir, Path.cwd())
        if output_dir
        else _script_dir() / "outputs_classified"
    )
    assert output_root is not None
    output_root.mkdir(parents=True, exist_ok=True)
    config1, config2, _, _ = _load_same_dir_configs()

    for legacy_dir in (
        output_root / "top1" / "images",
        output_root / "top2" / "images",
    ):
        if legacy_dir.exists():
            shutil.rmtree(legacy_dir)

    images = _iter_input_images(input_path)
    results = [
        process_auto_image(
            str(image),
            deepcopy(config1),
            deepcopy(config2),
            output_root,
            expected_cover_type=expected_cover_type,
        )
        for image in images
    ]
    top1_results = [
        result
        for result in results
        if result.get("detected_cover_type") == "top1"
    ]
    top2_results = [
        result
        for result in results
        if result.get("detected_cover_type") == "top2"
    ]
    _save_json(output_root / "results.json", results)
    _write_results_csv(output_root / "results.csv", results)
    _save_json(output_root / "top1" / "results.json", top1_results)
    _write_results_csv(
        output_root / "top1" / "results.csv",
        top1_results,
    )
    _save_json(output_root / "top2" / "results.json", top2_results)
    _write_results_csv(
        output_root / "top2" / "results.csv",
        top2_results,
    )
    ok_count = sum(result.get("is_ok") is True for result in results)
    print(
        f"processed={len(results)} "
        f"top1={len(top1_results)} top2={len(top2_results)} "
        f"ok={ok_count} ng={len(results) - ok_count}"
    )
    print(f"output={output_root}")
    return results, 0


def _normalize_algorithm(value: str | None) -> str:
    key = str(value or ACTIVE_ALGORITHM).strip().lower()
    aliases = {
        "auto": "auto",
        "0": "auto",
        "1": "top1",
        "top1": "top1",
        "config1": "top1",
        "2": "top2",
        "top2": "top2",
        "config2": "top2",
    }
    if key not in aliases:
        raise ValueError("algorithm must be auto/top1/top2")
    return aliases[key]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Station1: classify by inner circle, validate expected type, "
            "fit outer circle, and save a clean 1700x1700 crop."
        )
    )
    parser.add_argument(
        "--algorithm",
        "-a",
        default=ACTIVE_ALGORITHM,
        help="auto/top1/top2; top1/top2 override expected type",
    )
    parser.add_argument(
        "--input",
        "-i",
        default=None,
        help="single image or folder",
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        default=None,
        help="output root; default outputs_classified",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        algorithm = _normalize_algorithm(args.algorithm)
        config1, _, config1_path, config2_path = _load_same_dir_configs()
        default_input = _resolve_runtime_path(
            config1.get("input_path", "images"),
            config1_path.parent,
        )
        input_path = (
            _resolve_runtime_path(args.input, Path.cwd())
            if args.input
            else default_input
        )
        assert input_path is not None
        override = None if algorithm == "auto" else algorithm
        print(f"[VERSION] {VERSION}")
        print(f"[SCRIPT] {Path(__file__).resolve()}")
        print(f"[CONFIG1] {config1_path}")
        print(f"[CONFIG2] {config2_path}")
        print(f"[MODE] {algorithm}")
        print(f"[INPUT] {input_path}")
        _, exit_code = run_auto(
            str(input_path),
            args.output_dir,
            expected_cover_type=override,
        )
        return exit_code
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
