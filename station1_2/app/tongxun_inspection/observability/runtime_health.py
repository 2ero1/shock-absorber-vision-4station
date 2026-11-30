from __future__ import annotations

"""Runtime event logging, retention, and storage health checks."""

import json
import logging
import re
import shutil
import threading
import textwrap
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any


DATE_DIRECTORY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

FAILURE_EVENT_TYPES = {
    "BUSY_TRIGGER_REJECTED",
    "TRIGGER_REJECTED",
    "DISCONNECTED",
    "DISK_SPACE_LOW",
    "ERROR",
    "PLC_ERROR",
    "PLC_IMAGE_TIMEOUT",
    "PLC_QUEUE_FULL",
    "PLC_TRIGGER_ERROR",
    "PLC_TRIGGER_REJECTED",
    "PLC_TRIGGER_QUEUE_FULL",
    "SOURCE_FINALIZE_ERROR",
    "UNBOUND",
}

_STATION_NAMES = {"S1": "工位一", "S2": "工位二"}
_HOLE_NAMES = {"large": "大圆孔", "small": "小圆孔", "rectangle": "矩形孔"}
_EVENT_NAMES = {
    "READY": "已就绪",
    "STARTING": "启动中",
    "READY_CHECK": "正在检查全链路",
    "RECONNECTING": "相机自动重连中",
    "CAMERA_RECONNECTED": "相机已自动重连",
    "STARTED": "已启动",
    "STOPPED": "已停止",
    "PROCESSING": "开始检测",
    "ALGORITHM_CHANGED": "已切换算法",
    "DISCONNECTED": "相机已断开",
    "UNBOUND": "相机未绑定",
    "PLC_STARTING": "PLC服务启动中",
    "PLC_LISTENING": "PLC开始监听",
    "PLC_READY": "PLC服务已就绪",
    "PLC_STOPPED": "PLC服务已停止",
    "PLC_CONNECTED": "PLC客户端已连接",
    "PLC_DISCONNECTED": "PLC客户端已断开",
    "BUSY_TRIGGER_REJECTED": "设备忙，已拒绝本次触发",
    "TRIGGER_REJECTED": "工位未就绪，已拒绝本次触发",
    "DISK_SPACE_LOW": "磁盘空间不足",
    "PLC_IMAGE_TIMEOUT": "PLC等待图像超时",
    "PLC_QUEUE_FULL": "PLC结果队列已满",
    "PLC_TRIGGER_ERROR": "PLC触发失败",
    "PLC_TRIGGER_REJECTED": "PLC触发被拒绝",
    "PLC_TRIGGER_RECEIVED": "收到PLC触发",
    "PLC_TRIGGER_QUEUED": "PLC触发已暂存",
    "PLC_TRIGGER_QUEUE_FULL": "PLC触发队列已满",
    "PLC_TRIGGER_DISPATCHED": "触发已分派",
    "PLC_TRIGGER_ACKNOWLEDGED": "触发已确认",
    "PLC_REGISTER_WRITE": "PLC触发寄存器原始写入",
    "SCMVS_TRIGGER_SENT": "SCMVS网络触发已发送",
    "FTP_IMAGE_IGNORED": "无对应触发的FTP图片已忽略",
    "FTP_IMAGE_IGNORE_ERROR": "无对应触发的FTP图片处理失败",
    "FTP_IMAGE_RECEIVED": "已收到FTP图片",
    "SOURCE_FINALIZE_ERROR": "原图归档失败",
    "MANUAL_TRIGGER_RECEIVED": "收到软件触发",
    "MANUAL_TRIGGER_ERROR": "软件触发失败",
    "MANUAL_IMAGE_TIMEOUT": "软件等待图像超时",
    "FTP_IMAGE_IGNORED": "忽略未关联的FTP图片",
    "FTP_IMAGE_IGNORE_ERROR": "未关联图片处理失败",
    "WAITING_FTP_IMAGE": "等待FTP图片",
}

_S2_REASON_REPLACEMENTS = (
    ("TOP1_EDGE_CIRCLE_NOT_FOUND", "未找到符合条件的边缘圆"),
    ("TOP1_CIRCLE_NOT_FOUND", "未找到符合条件的圆"),
    # Compatibility wording for older detail records. The current config2
    # pipeline no longer searches an inner dark seed.
    ("OUTER_RING_INNER_DARK_SEED_NOT_FOUND", "未找到外圈暗环"),
    ("OUTER_RING_INNER_DARK_SEED_NOT_FOUND_IN_AREA", "指定区域内未找到外圈暗环"),
    ("OUTER_RING_SEARCH_RADII_EMPTY", "外圈搜索半径为空"),
    ("OUTER_RING_SEARCH_RADIUS_CONFIG_INVALID", "外圈搜索半径配置无效"),
    ("OUTER_RING_FIT_FAILED", "外圈拟合失败"),
    ("OUTER_RING_RAW_POINTS_TOO_FEW", "外圈有效点数量不足"),
    ("OUTER_RING_INLIERS_TOO_FEW", "外圈内点数量不足"),
    ("OUTER_RING_COVERAGE_TOO_LOW", "外圈覆盖率过低"),
    ("OUTER_RING_FIT_RMS_TOO_HIGH", "外圈拟合误差过大"),
    ("OUTER_RING_RADIUS_OUT_OF_RANGE", "外圈半径超出范围"),
    ("OUTER_RING_CENTER_OFFSET_TOO_LARGE", "外圈中心偏移过大"),
    ("CENTER_NOT_FOUND", "未找到工件中心"),
    ("CENTER_SCORE_TOO_LOW", "工件中心评分过低"),
    ("CENTER_RADIAL_GRID_FALLBACK_NO_HYPOTHESIS", "中心搜索未形成有效候选"),
    ("CENTER_RADIAL_GRID_FALLBACK_SUPPORT_TOO_LOW", "中心候选支持度过低"),
    ("CENTER_RADIAL_GRID_FALLBACK_COVERAGE_TOO_LOW", "中心候选覆盖率过低"),
    ("CENTER_RADIAL_REFINE_COVERAGE_TOO_LOW_AFTER_OUTLIER_REJECT", "剔除异常点后中心覆盖率过低"),
    ("CENTER_RADIAL_REFINE_RADIUS_OUT_OF_RANGE", "中心半径超出范围"),
    ("CENTER_RADIAL_REFINE_FIT_RMS_TOO_LARGE", "中心拟合误差过大"),
    ("IMAGE_NOT_FOUND_OR_UNREADABLE", "图片不存在或无法读取"),
    ("ANNULUS_INVALID", "环形检测区域无效"),
    ("arc_coverage_too_low", "圆弧覆盖率过低"),
    ("radius_too_small", "半径过小"),
    ("radius_too_large", "半径过大"),
    ("center_outside_angle_or_near_boundary", "圆心超出角度范围或接近边界"),
    ("center_radius_out_of_range", "圆心半径超出范围"),
    ("center_outside_annulus", "圆心位于环形区域外"),
    ("fit_rms_too_large", "拟合误差过大"),
    ("RuntimeError", "运行错误"),
    ("RectCenterDebugError", "中心检测错误"),
    ("Station2AlgorithmError", "工位二算法错误"),
)


def localize_reason(value: object) -> str:
    """Translate operator-facing station-2 diagnostics without changing raw data."""
    text = str(value or "").strip()
    if not text:
        return text
    for source, target in _S2_REASON_REPLACEMENTS:
        text = text.replace(source, target)
    return text
_OPERATOR_HIDDEN_EVENTS = {
    "PLC_TRIGGER_DISPATCHED",
    "PLC_TRIGGER_ACKNOWLEDGED",
    "PLC_REGISTER_WRITE",
    "PLC_RESULT_QUEUED",
}


def _is_failure_event(record: Mapping[str, object]) -> bool:
    event_type = str(record.get("type") or "")
    return (
        record.get("ok") is False
        or event_type in FAILURE_EVENT_TYPES
        or event_type.endswith("_ERROR")
        or event_type.endswith("_REJECTED")
        or event_type.endswith("_TIMEOUT")
    )


def _prepare_event_for_log(event: Mapping[str, object]) -> dict[str, object]:
    record = dict(event)
    event_type = str(record.get("type") or "")
    is_failure = _is_failure_event(record)
    if not is_failure:
        return record

    raw_reason = str(record.get("reason") or record.get("error") or "").strip()
    reason = localize_reason(raw_reason)
    if not reason:
        reason = f"{_EVENT_NAMES.get(event_type, event_type) or '失败'}事件未提供具体原因"
    if not raw_reason:
        raw_reason = f"{event_type or '失败'}事件未提供具体原因"
    record["reason"] = raw_reason
    # Keep the detail JSONL diagnostic value untouched; only the operator
    # rendering receives the localized text.
    record["display_reason"] = reason
    return record


def _is_unchanged_register_write(record: Mapping[str, object]) -> bool:
    return (
        record.get("type") == "PLC_REGISTER_WRITE"
        and "old_value" in record
        and "new_value" in record
        and record.get("old_value") == record.get("new_value")
    )


def _short_time(record: Mapping[str, object], now: datetime) -> str:
    raw = str(record.get("time") or "")
    if len(raw) >= 19 and raw[10] == "T":
        return raw[11:19]
    return now.strftime("%H:%M:%S")


def _compact_reason(value: object) -> str:
    reason = str(value or "").strip()
    reason = re.sub(r"^工位[一二]任务处理失败：[^：]+：", "", reason)
    parts = [part.strip() for part in reason.split("；") if part.strip()]
    frame_errors: list[str] = []
    prefix = ""
    for index, part in enumerate(parts):
        match = re.search(r"第\d+张[：:](.+)$", part)
        if match is None:
            frame_errors = []
            break
        if index == 0:
            prefix = part[: match.start()].rstrip("：:")
        frame_errors.append(match.group(1).strip())
    if frame_errors and len(set(frame_errors)) == 1:
        summary = f"{len(frame_errors)}张均为{frame_errors[0]}"
        return f"{prefix}：{summary}" if prefix else summary
    return reason


def _wrapped_field(label: str, value: object, width: int = 72) -> list[str]:
    text = _compact_reason(value) if label == "原因" else str(value).strip()
    if not text:
        return []
    return textwrap.wrap(
        text,
        width=width,
        initial_indent=f"  {label}：",
        subsequent_indent="    ",
        break_long_words=True,
        break_on_hyphens=False,
    )


def _seconds(value: object) -> str | None:
    try:
        milliseconds = float(value)
    except (TypeError, ValueError):
        return None
    if milliseconds < 0:
        return None
    return f"{milliseconds / 1000:.2f}秒"


def _result_timing(record: Mapping[str, object]) -> str | None:
    timings = record.get("timings_ms")
    if not isinstance(timings, Mapping):
        return None
    values = []
    for key, label in (
        ("total_to_result", "总计"),
        ("capture_total", "拍照"),
        ("algorithm_parallel_total", "原算法"),
    ):
        formatted = _seconds(timings.get(key))
        if formatted is not None:
            values.append(f"{label}{formatted}")
    hole_timings = record.get("hole_inference_timings_ms")
    if isinstance(hole_timings, Mapping):
        formatted = _seconds(hole_timings.get("total"))
        if formatted is not None:
            values.append(f"孔洞模型{formatted}")
    return "；".join(values) or None


def _hole_count_summary(record: Mapping[str, object]) -> str | None:
    actual = record.get("hole_counts")
    expected = record.get("hole_expected_counts")
    if not isinstance(actual, Mapping) or not isinstance(expected, Mapping):
        return None
    parts = []
    for name, wanted in expected.items():
        parts.append(f"{_HOLE_NAMES.get(str(name), str(name))} {actual.get(name, 0)}/{wanted}")
    return "，".join(parts) + "（实际/要求）" if parts else None


def format_operator_event(
    event: Mapping[str, object],
    *,
    now: datetime | None = None,
) -> str | None:
    """Format one event for operators; full data remains in the detail JSONL."""
    record = _prepare_event_for_log(event)
    event_type = str(record.get("type") or "未知事件")
    if event_type in _OPERATOR_HIDDEN_EVENTS:
        return None
    current = now or datetime.now()
    station = _STATION_NAMES.get(str(record.get("station") or ""), "")
    prefix = f"{station} | " if station else ""

    if event_type == "RESULT":
        status = str(record.get("hole_detection_status") or ("OK" if record.get("ok") is True else "NG"))
        title = f"检测结果：{status}"
    elif event_type == "PLC_RESULT_SENT":
        title = f"PLC已发送结果：{'OK' if record.get('ok') is True else 'NG'}"
    elif event_type in _EVENT_NAMES:
        title = _EVENT_NAMES[event_type]
    elif event_type == "ERROR" or event_type.endswith("_ERROR"):
        title = "检测失败" if station else "运行错误"
    else:
        title = event_type

    lines = [f"[{_short_time(record, current)}] {prefix}{title}"]
    if event_type == "PROCESSING":
        frame_count = record.get("frame_count")
        if isinstance(frame_count, int) and not isinstance(frame_count, bool):
            lines.append(f"  拍摄数量：{frame_count}张")
    if event_type == "ALGORITHM_CHANGED" and record.get("algorithm"):
        lines.append(f"  当前算法：{record['algorithm']}")
    if event_type == "RESULT":
        hole_counts = _hole_count_summary(record)
        if hole_counts:
            lines.extend(_wrapped_field("孔洞数量", hole_counts))
        stage = str(record.get("diagnostic_stage") or "").strip()
        hint = str(record.get("diagnostic_hint") or "").strip()
        if stage and record.get("ok") is not True:
            lines.extend(_wrapped_field("算法阶段", stage))
        if hint and record.get("ok") is not True:
            lines.extend(_wrapped_field("处理建议", hint))
        timing = _result_timing(record)
        if timing:
            lines.extend(_wrapped_field("耗时", timing))
    is_failure = _is_failure_event(record)
    if is_failure and event_type != "PLC_RESULT_SENT":
        lines.extend(_wrapped_field("原因", record.get("display_reason") or record.get("reason") or record.get("error")))
    return "\n".join(lines)


class EventLogWriter:
    def __init__(
        self,
        directory: Path | str,
        *,
        today: Callable[[], date] = date.today,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.directory = Path(directory)
        self._today = today
        self._now = now
        self._lock = threading.Lock()

    def write(self, event: Mapping[str, object]) -> None:
        record = _prepare_event_for_log(event)
        if _is_unchanged_register_write(record):
            return
        detail_line = json.dumps(
            record,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        operator_text = format_operator_event(record, now=self._now())
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            day = self._today().isoformat()
            station = str(record.get("station") or "SYSTEM").upper()
            if station not in {"S1", "S2"}:
                station = "SYSTEM"
            detail_target = self.directory / f"details-{station}-{day}.jsonl"
            with detail_target.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(detail_line)
                handle.write("\n")
            if operator_text is not None:
                operator_target = self.directory / f"events-{day}.log"
                with operator_target.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(operator_text)
                    handle.write("\n\n")

    def clear_today_operator_log(self) -> Path:
        """Truncate only today's operator-facing events log."""
        with self._lock:
            target = self.directory / f"events-{self._today().isoformat()}.log"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")
            return target


def clear_today_service_log(
    directory: Path | str,
    *,
    today: Callable[[], date] = date.today,
    handlers: list[logging.Handler] | tuple[logging.Handler, ...] | None = None,
) -> Path:
    """Truncate today's service log, preserving an active FileHandler stream."""
    target = (Path(directory) / f"service-{today().isoformat()}.log").resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target_key = str(target).casefold()
    matched = False
    for handler in handlers or ():
        if not isinstance(handler, logging.FileHandler):
            continue
        try:
            handler_target = str(Path(handler.baseFilename).resolve()).casefold()
        except (OSError, ValueError):
            continue
        if handler_target != target_key:
            continue
        handler.acquire()
        try:
            handler.flush()
            if handler.stream is not None:
                handler.stream.seek(0)
                handler.stream.truncate()
                handler.stream.flush()
            matched = True
        finally:
            handler.release()
    if not matched:
        target.write_text("", encoding="utf-8")
    return target


def prune_dated_directories(
    root: Path | str,
    retention_days: int,
    today: date,
) -> list[Path]:
    directory = Path(root)
    if not directory.is_dir():
        return []
    cutoff = today - timedelta(days=retention_days)
    deleted: list[Path] = []
    for child in sorted(directory.iterdir()):
        if not child.is_dir():
            continue
        if DATE_DIRECTORY_PATTERN.fullmatch(child.name) is None:
            continue
        try:
            directory_date = date.fromisoformat(child.name)
        except ValueError:
            continue
        if directory_date >= cutoff:
            continue
        shutil.rmtree(child)
        deleted.append(child)
    return deleted


def _nearest_existing_path(path: Path) -> Path:
    candidate = path.resolve()
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def has_required_free_space(
    path: Path | str,
    minimum_mb: int,
    disk_usage: Callable[[Path], Any] = shutil.disk_usage,
) -> bool:
    required_bytes = minimum_mb * 1024 * 1024
    try:
        free_bytes = int(disk_usage(_nearest_existing_path(Path(path))).free)
    except OSError:
        return False
    return free_bytes >= required_bytes


def cleanup_oldest_files_until_free_space(
    roots: list[Path] | tuple[Path, ...],
    threshold_gb: int = 30,
    *,
    disk_usage: Callable[[Path], Any] = shutil.disk_usage,
) -> list[Path]:
    """Delete oldest archived logs/images until the data volume reaches a floor.

    Only files below the explicitly supplied data/log/result roots are eligible;
    callers must never pass the application InstallRoot.  Active incoming and
    processing directories are intentionally not supplied by the runtime.
    """
    threshold_bytes = int(threshold_gb) * 1024 * 1024 * 1024
    if threshold_bytes <= 0:
        raise ValueError("threshold_gb must be greater than 0")
    existing = [_nearest_existing_path(Path(root)) for root in roots]
    if not existing:
        return []
    try:
        if all(int(disk_usage(path).free) >= threshold_bytes for path in existing):
            return []
    except OSError:
        return []

    candidates: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        directory = Path(root)
        if not directory.is_dir():
            continue
        for path in directory.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in {
                ".log", ".jsonl", ".json", ".jpg", ".jpeg", ".png", ".bmp",
            }:
                continue
            key = str(path.resolve()).casefold()
            if key not in seen:
                seen.add(key)
                candidates.append(path)
    candidates.sort(key=lambda path: (path.stat().st_mtime_ns, str(path).casefold()))
    deleted: list[Path] = []
    for path in candidates:
        try:
            path.unlink()
            deleted.append(path)
        except OSError:
            continue
        try:
            if all(int(disk_usage(item).free) >= threshold_bytes for item in existing):
                break
        except OSError:
            break
    return deleted
