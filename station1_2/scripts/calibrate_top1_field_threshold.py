from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
from typing import Any

from tongxun_inspection.pipeline import HoleDetector, validate_hole_package


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError(f"JSON root must be an object: {path}")
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _task_id(path: Path) -> str:
    stem = path.stem
    if stem.endswith("_cover"):
        stem = stem[: -len("_cover")]
    parts = stem.rsplit("_", 1)
    if len(parts) != 2 or not parts[1].isdigit():
        raise RuntimeError(f"Cannot derive task id from crop name: {path.name}")
    return parts[0]


def _counts(detections: tuple[Any, ...], threshold: float) -> dict[str, int]:
    result = {"large": 0, "small": 0}
    for item in detections:
        if item.confidence >= threshold:
            result[item.class_name] += 1
    return result


def _canonical_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def calibrate(args: argparse.Namespace) -> None:
    source = args.source.resolve()
    crops = args.crops.resolve()
    output = args.output.resolve()
    report_path = args.report.resolve()
    if output.exists():
        raise RuntimeError(f"Output package already exists: {output}")
    if not crops.is_dir():
        raise RuntimeError(f"Crop directory does not exist: {crops}")
    validate_hole_package(source, "top1")

    normal_tasks = set(args.normal_task)
    ng_tasks = set(args.ng_task)
    if not normal_tasks or not ng_tasks or normal_tasks & ng_tasks:
        raise RuntimeError("Normal and NG task lists must be non-empty and disjoint")

    detector = HoleDetector.from_package(source)
    detector.config["threshold"] = args.inference_floor
    expected = {"large": 6, "small": 6}
    records: list[dict[str, Any]] = []
    discovered: set[str] = set()
    for crop in sorted(crops.glob("*.png")):
        task_id = _task_id(crop)
        if task_id not in normal_tasks and task_id not in ng_tasks:
            continue
        discovered.add(task_id)
        result = detector.predict(crop)
        if result.status == "ERROR":
            raise RuntimeError(f"Inference failed for {crop.name}: {result.reason}")
        counts = _counts(result.detections, args.threshold)
        records.append(
            {
                "task_id": task_id,
                "frame": crop.name,
                "label": "normal" if task_id in normal_tasks else "ng",
                "counts": counts,
                "exact": counts == expected,
                "confidences": {
                    name: sorted(
                        round(item.confidence, 6)
                        for item in result.detections
                        if item.class_name == name
                    )
                    for name in expected
                },
            }
        )
    required = normal_tasks | ng_tasks
    if discovered != required:
        missing = sorted(required - discovered)
        raise RuntimeError(f"Calibration crops are missing tasks: {missing}")

    task_summary: list[dict[str, Any]] = []
    for task_id in sorted(required):
        frames = [item for item in records if item["task_id"] == task_id]
        exact_frames = sum(bool(item["exact"]) for item in frames)
        label = "normal" if task_id in normal_tasks else "ng"
        task_summary.append(
            {
                "task_id": task_id,
                "label": label,
                "frame_count": len(frames),
                "exact_frames": exact_frames,
                "passed": (
                    exact_frames >= args.min_normal_exact_frames
                    if label == "normal"
                    else exact_frames == 0
                ),
            }
        )
    failed = [item for item in task_summary if not item["passed"]]
    if failed:
        raise RuntimeError(f"Field threshold acceptance failed: {failed}")

    source_model = source / "model.onnx"
    evidence = {
        "schema_version": 1,
        "project": "top1",
        "source_release_id": _read_json(source / "deployment-manifest.json")[
            "release_id"
        ],
        "source_model_sha256": _sha256(source_model),
        "selected_threshold": args.threshold,
        "inference_floor": args.inference_floor,
        "normal_acceptance": {
            "minimum_exact_frames_per_task": args.min_normal_exact_frames,
            "task_count": len(normal_tasks),
        },
        "ng_acceptance": {
            "maximum_exact_frames_per_task": 0,
            "task_count": len(ng_tasks),
        },
        "tasks": task_summary,
        "frames": records,
    }
    lock_id = _canonical_hash(evidence)
    evidence["threshold_lock_id"] = lock_id
    _write_json(report_path, evidence)

    output.mkdir(parents=True)
    shutil.copy2(source_model, output / "model.onnx")
    config = deepcopy(_read_json(source / "model-config.json"))
    config["threshold"] = args.threshold
    config["threshold_lock_id"] = lock_id
    _write_json(output / "model-config.json", config)

    generated_at = datetime.now(timezone.utc)
    manifest = deepcopy(_read_json(source / "deployment-manifest.json"))
    manifest["generated_at"] = generated_at.isoformat()
    manifest["release_id"] = (
        f"top1-field-{generated_at.strftime('%Y%m%dT%H%M%SZ')}-"
        f"{_sha256(source_model)[:12]}"
    )
    manifest["threshold_lock"] = {
        "id": lock_id,
        "path": str(report_path),
        "selected_threshold": args.threshold,
    }
    manifest["field_calibration"] = {
        "report_path": str(report_path),
        "report_sha256": _sha256(report_path),
        "source_package": str(source),
        "weights_retrained": False,
    }
    manifest["files"] = {
        name: {
            "sha256": _sha256(output / name),
            "size": (output / name).stat().st_size,
        }
        for name in ("model-config.json", "model.onnx")
    }
    _write_json(output / "deployment-manifest.json", manifest)
    validate_hole_package(output, "top1")
    print(f"package={output}")
    print(f"report={report_path}")
    print(f"threshold={args.threshold:.2f}")
    print(f"normal_tasks={len(normal_tasks)} ng_tasks={len(ng_tasks)}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a complete Top1 package from field threshold evidence"
    )
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--crops", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--threshold", type=float, default=0.50)
    parser.add_argument("--inference-floor", type=float, default=0.30)
    parser.add_argument("--min-normal-exact-frames", type=int, default=2)
    parser.add_argument("--normal-task", action="append", default=[])
    parser.add_argument("--ng-task", action="append", default=[])
    args = parser.parse_args()
    if not 0 < args.inference_floor <= args.threshold <= 1:
        parser.error("Require 0 < inference-floor <= threshold <= 1")
    if args.min_normal_exact_frames <= 0:
        parser.error("min-normal-exact-frames must be positive")
    return args


if __name__ == "__main__":
    calibrate(parse_args())
