from __future__ import annotations

import json
import os
import uuid
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any


STATION1_CAMERA_SERIAL = "DB1593547"


@dataclass(frozen=True)
class Station1Config:
    enabled: bool
    camera_serial: str
    camera_ip: str
    trigger_source: str
    exposure_time_us: float
    gain: float
    frame_timeout_ms: int
    multi_shot_count: int
    multi_shot_interval_ms: int
    algorithm_max_workers: int
    opencv_num_threads: int
    reconnect_interval_ms: int
    keep_source_image: bool
    algorithm_root: Path
    top1_model_package: Path
    top2_model_package: Path
    mvs_import_dir: Path


@dataclass(frozen=True)
class Station2Config:
    enabled: bool
    camera_ip: str
    incoming_dir: Path
    processing_dir: Path
    error_dir: Path
    algorithm: str
    file_stable_interval_ms: int
    file_stable_checks: int
    keep_source_image: bool
    network_trigger: Station2NetworkTriggerConfig
    algorithm_root: Path


@dataclass(frozen=True)
class PreflightIssue:
    code: str
    message: str
    blocking: bool


@dataclass(frozen=True)
class FtpConfig:
    server_tool: Path | None
    listen_port: int
    username: str


@dataclass(frozen=True)
class LoggingConfig:
    directory: Path
    retention_days: int


@dataclass(frozen=True)
class DebugConfig:
    save_final_debug: bool
    save_intermediate_images: bool
    retention_days: int
    min_free_space_mb: int
    disk_cleanup_threshold_gb: int
    disk_cleanup_interval_seconds: int


@dataclass(frozen=True)
class Station2NetworkTriggerConfig:
    host: str
    port: int
    payload: str
    append_newline: bool
    connect_timeout_ms: int
    send_timeout_ms: int
    image_timeout_ms: int


@dataclass(frozen=True)
class PlcStationConfig:
    trigger_address: int
    result_address: int


@dataclass(frozen=True)
class PlcStation2Config(PlcStationConfig):
    angle_address: int


@dataclass(frozen=True)
class PlcConfig:
    enabled: bool
    mode: str
    bind_host: str
    port: int
    unit_id: int
    poll_interval_ms: int
    queue_maxsize: int
    station1: PlcStationConfig
    station2: PlcStation2Config


@dataclass(frozen=True)
class ServiceConfig:
    bind_host: str
    port: int
    event_history_limit: int


@dataclass(frozen=True)
class RuntimeConfig:
    data_root: Path
    output_root: Path
    station1: Station1Config
    station2: Station2Config
    ftp: FtpConfig
    logging: LoggingConfig
    debug: DebugConfig
    service: ServiceConfig
    plc: PlcConfig

    def with_data_root(self, data_root: Path | str) -> "RuntimeConfig":
        root = Path(data_root)
        picture_root = root / "picture"
        station2_root = picture_root / "station2"
        return replace(
            self,
            data_root=root,
            output_root=root / "results",
            station2=replace(
                self.station2,
                incoming_dir=station2_root / "incoming",
                processing_dir=station2_root / "processing",
                error_dir=station2_root / "error",
            ),
            logging=replace(self.logging, directory=root / "logs"),
        )

    def with_product_algorithm(self, algorithm: str) -> "RuntimeConfig":
        if algorithm not in {"config1", "config2"}:
            raise ValueError("两工位产品类型只允许config1或config2")
        return replace(self, station2=replace(self.station2, algorithm=algorithm))

    def with_station2_algorithm(self, algorithm: str) -> "RuntimeConfig":
        return self.with_product_algorithm(algorithm)


DEFAULT_DATA: dict[str, Any] = {
    "data_root": "data",
    "output_root": "data/results",
    "station1": {
        "enabled": True,
        "camera_serial": STATION1_CAMERA_SERIAL,
        "camera_ip": "192.168.6.101",
        "trigger_source": "Software",
        "exposure_time_us": 4000.0,
        "gain": 6.0,
        "frame_timeout_ms": 3000,
        "multi_shot_count": 1,
        "multi_shot_interval_ms": 0,
        "algorithm_max_workers": 3,
        "opencv_num_threads": 4,
        "reconnect_interval_ms": 2000,
        "keep_source_image": False,
        "algorithm_root": "external/station1_algorithm",
        "top1_model_package": "models/top1",
        "top2_model_package": "models/top2",
        "mvs_import_dir": "vendor/MVS/MvImport",
    },
    "station2": {
        "enabled": True,
        "camera_ip": "192.168.6.102",
        "incoming_dir": "data/picture/station2/incoming",
        "processing_dir": "data/picture/station2/processing",
        "error_dir": "data/picture/station2/error",
        "algorithm": "config1",
        "file_stable_interval_ms": 200,
        "file_stable_checks": 3,
        "keep_source_image": False,
        "algorithm_root": "external/station2_algorithm",
        "network_trigger": {
            "host": "192.168.6.102",
            "port": 2000,
            "payload": "trigger",
            "append_newline": False,
            "connect_timeout_ms": 1000,
            "send_timeout_ms": 1000,
            "image_timeout_ms": 5000,
        },
    },
    "ftp": {
        "server_tool": "",
        "listen_port": 2121,
        "username": "station2_camera",
    },
    "logging": {
        "directory": "data/logs",
        "retention_days": 30,
    },
    "debug": {
        "save_final_debug": True,
        "save_intermediate_images": False,
        "retention_days": 30,
        "min_free_space_mb": 2048,
        "disk_cleanup_threshold_gb": 30,
        "disk_cleanup_interval_seconds": 60,
    },
    "service": {
        "bind_host": "127.0.0.1",
        "port": 18080,
        "event_history_limit": 1000,
    },
    "plc": {
        "enabled": False,
        "mode": "server",
        "bind_host": "192.168.6.100",
        "port": 2000,
        "unit_id": 1,
        "poll_interval_ms": 50,
        "queue_maxsize": 100,
        "station1": {
            "trigger_address": 0,
            "result_address": 1,
        },
        "station2": {
            "trigger_address": 9,
            "result_address": 10,
            "angle_address": 11,
        },
    },
}


def _merge_defaults(defaults: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(defaults)
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(defaults.get(key), dict):
            merged[key] = _merge_defaults(defaults[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _migrate_runtime_data(data: dict[str, Any]) -> dict[str, Any]:
    migrated = _merge_defaults(DEFAULT_DATA, data)
    for key in (
        "host",
        "connect_timeout_ms",
        "request_timeout_ms",
        "reconnect_interval_ms",
        "ack_poll_interval_ms",
    ):
        migrated["plc"].pop(key, None)
    migrated["plc"]["station1"].pop("angle_address", None)
    return migrated


def _plc_integer(value: Any, field: str) -> int:
    if type(value) is not int:
        raise ValueError(f"plc.{field}必须是整数")
    return value


def _integer(value: Any, field: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{field}必须是整数")
    return value


def _validate(data: dict[str, Any]) -> None:
    if str(data["station1"]["camera_serial"]).strip() != STATION1_CAMERA_SERIAL:
        raise ValueError(f"station1.camera_serial固定为{STATION1_CAMERA_SERIAL}，不允许修改")
    algorithm = str(data["station2"]["algorithm"])
    if algorithm not in {"config1", "config2"}:
        raise ValueError("station2.algorithm只允许config1或config2")
    if int(data["station1"]["frame_timeout_ms"]) <= 0:
        raise ValueError("frame_timeout_ms必须大于0")
    if int(data["station1"]["multi_shot_count"]) <= 0:
        raise ValueError("station1.multi_shot_count必须大于0")
    if int(data["station1"]["multi_shot_interval_ms"]) < 0:
        raise ValueError("station1.multi_shot_interval_ms必须大于等于0")
    if int(data["station1"]["algorithm_max_workers"]) <= 0:
        raise ValueError("station1.algorithm_max_workers必须大于0")
    if int(data["station1"]["opencv_num_threads"]) <= 0:
        raise ValueError("station1.opencv_num_threads必须大于0")
    try:
        exposure_time_us = float(data["station1"]["exposure_time_us"])
        gain = float(data["station1"]["gain"])
    except (TypeError, ValueError) as exc:
        raise ValueError("station1.exposure_time_us和gain必须是数值") from exc
    if not exposure_time_us > 0:
        raise ValueError("station1.exposure_time_us必须大于0")
    if not gain >= 0:
        raise ValueError("station1.gain必须大于等于0")
    if int(data["station2"]["file_stable_checks"]) <= 0:
        raise ValueError("file_stable_checks必须大于0")
    directories = {
        Path(data["station2"]["incoming_dir"]),
        Path(data["station2"]["processing_dir"]),
        Path(data["station2"]["error_dir"]),
    }
    if len(directories) != 3:
        raise ValueError("工位二incoming、processing和error目录必须不同")
    plc = data["plc"]
    if plc["mode"] != "server":
        raise ValueError("plc.mode只允许server")
    if not 1 <= _plc_integer(plc["port"], "port") <= 65535:
        raise ValueError("plc.port必须在1到65535之间")
    if not 0 <= _plc_integer(plc["unit_id"], "unit_id") <= 255:
        raise ValueError("plc.unit_id必须在0到255之间")
    for key in ("poll_interval_ms", "queue_maxsize"):
        if _plc_integer(plc[key], key) <= 0:
            raise ValueError(f"plc.{key}必须大于0")
    addresses = []
    station_fields = {
        "station1": ("trigger_address", "result_address"),
        "station2": ("trigger_address", "result_address", "angle_address"),
    }
    for station, fields in station_fields.items():
        for field in fields:
            address = _plc_integer(plc[station][field], f"{station}.{field}")
            if not 0 <= address <= 65535:
                raise ValueError(f"plc.{station}.{field}必须在0到65535之间")
            addresses.append(address)
    if len(set(addresses)) != len(addresses):
        raise ValueError("PLC寄存器地址重复")
    network_trigger = data["station2"]["network_trigger"]
    if not 1 <= _plc_integer(network_trigger["port"], "station2.network_trigger.port") <= 65535:
        raise ValueError("station2.network_trigger.port必须在1到65535之间")
    if not isinstance(network_trigger["payload"], str) or not network_trigger["payload"]:
        raise ValueError("station2.network_trigger.payload不能为空")
    for key in ("connect_timeout_ms", "send_timeout_ms", "image_timeout_ms"):
        if _plc_integer(network_trigger[key], f"station2.network_trigger.{key}") <= 0:
            raise ValueError(f"station2.network_trigger.{key}必须大于0")
    if _plc_integer(data["logging"]["retention_days"], "logging.retention_days") <= 0:
        raise ValueError("logging.retention_days must be greater than 0")
    if _plc_integer(data["debug"]["retention_days"], "debug.retention_days") <= 0:
        raise ValueError("debug.retention_days must be greater than 0")
    if _plc_integer(data["debug"]["min_free_space_mb"], "debug.min_free_space_mb") < 0:
        raise ValueError("debug.min_free_space_mb cannot be negative")
    if _plc_integer(data["debug"]["disk_cleanup_threshold_gb"], "debug.disk_cleanup_threshold_gb") < 1:
        raise ValueError("debug.disk_cleanup_threshold_gb must be at least 1")
    if _plc_integer(data["debug"]["disk_cleanup_interval_seconds"], "debug.disk_cleanup_interval_seconds") < 10:
        raise ValueError("debug.disk_cleanup_interval_seconds must be at least 10")
    service = data["service"]
    if service["bind_host"] != "127.0.0.1":
        raise ValueError("service.bind_host固定为127.0.0.1，只允许本机.NET访问")
    if not 1 <= _integer(service["port"], "service.port") <= 65535:
        raise ValueError("service.port必须在1到65535之间")
    if _integer(
        service["event_history_limit"], "service.event_history_limit"
    ) <= 0:
        raise ValueError("service.event_history_limit必须大于0")


def _resolve_data_path(config_path: Path, value: str | Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    config_directory = config_path.resolve().parent
    release_root = (
        config_directory.parent
        if config_directory.name.lower() == "config"
        else config_directory
    )
    return (release_root / path).resolve()


def _from_data(data: dict[str, Any], config_path: Path) -> RuntimeConfig:
    _validate(data)
    station1_data = dict(data["station1"])
    station1_data["exposure_time_us"] = float(station1_data["exposure_time_us"])
    station1_data["gain"] = float(station1_data["gain"])
    for key in (
        "algorithm_root",
        "top1_model_package",
        "top2_model_package",
        "mvs_import_dir",
    ):
        station1_data[key] = Path(station1_data[key])
    station1 = Station1Config(**station1_data)
    station2_data = dict(data["station2"])
    for key in ("incoming_dir", "processing_dir", "error_dir"):
        station2_data[key] = _resolve_data_path(config_path, station2_data[key])
    station2_data["algorithm_root"] = Path(station2_data["algorithm_root"])
    station2_data["network_trigger"] = Station2NetworkTriggerConfig(
        **station2_data["network_trigger"]
    )
    ftp_data = dict(data["ftp"])
    ftp_tool = str(ftp_data["server_tool"]).strip()
    ftp_data["server_tool"] = Path(ftp_tool).resolve() if ftp_tool else None
    plc_data = dict(data["plc"])
    plc_data["station1"] = PlcStationConfig(**plc_data["station1"])
    plc_data["station2"] = PlcStation2Config(**plc_data["station2"])
    return RuntimeConfig(
        data_root=_resolve_data_path(config_path, data["data_root"]),
        output_root=_resolve_data_path(config_path, data["output_root"]),
        station1=station1,
        station2=Station2Config(**station2_data),
        ftp=FtpConfig(**ftp_data),
        logging=LoggingConfig(
            directory=_resolve_data_path(config_path, data["logging"]["directory"]),
            retention_days=data["logging"]["retention_days"],
        ),
        debug=DebugConfig(**data["debug"]),
        service=ServiceConfig(**data["service"]),
        plc=PlcConfig(**plc_data),
    )


def _json_ready(config: RuntimeConfig) -> dict[str, Any]:
    data = asdict(config)
    data["data_root"] = str(config.data_root)
    data["output_root"] = str(config.output_root)
    for key in (
        "algorithm_root",
        "top1_model_package",
        "top2_model_package",
        "mvs_import_dir",
    ):
        data["station1"][key] = str(getattr(config.station1, key))
    for key in ("incoming_dir", "processing_dir", "error_dir", "algorithm_root"):
        data["station2"][key] = str(getattr(config.station2, key))
    data["ftp"]["server_tool"] = (
        "" if config.ftp.server_tool is None else str(config.ftp.server_tool)
    )
    data["logging"]["directory"] = str(config.logging.directory)
    return data


def _replace_config_file(temporary_path: Path, target: Path) -> None:
    if os.name != "nt" or not target.exists():
        os.replace(temporary_path, target)
        return

    import ctypes

    replace_file = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    replace_file.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    replace_file.restype = ctypes.c_int
    if not replace_file(
        str(target),
        str(temporary_path),
        None,
        0,
        None,
        None,
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def save_runtime_config(path: Path | str, config: RuntimeConfig) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary_path.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(_json_ready(config), handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_config_file(temporary_path, target)
    finally:
        temporary_path.unlink(missing_ok=True)


def load_runtime_config(path: Path | str) -> RuntimeConfig:
    target = Path(path)
    if not target.is_file():
        config = _from_data(json.loads(json.dumps(DEFAULT_DATA)), target)
        save_runtime_config(target, config)
        return config
    with target.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("runtime.json必须是JSON对象")
    return _from_data(_migrate_runtime_data(data), target)


def resolve_release_path(config_path: Path, value: Path) -> Path:
    """Resolve relative runtime paths from the release root, not the CWD."""
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    release_root = Path(config_path).resolve().parent.parent
    return (release_root / path).resolve()


def _missing_asset_issue(code: str, path: Path) -> PreflightIssue:
    return PreflightIssue(code, f"缺少运行必需文件：{path}", True)


def check_runtime_assets(
    config: RuntimeConfig,
    config_path: Path,
) -> list[PreflightIssue]:
    """Return all enabled-station asset problems before workers are started."""
    issues: list[PreflightIssue] = []
    if config.station1.enabled:
        station1_root = resolve_release_path(config_path, config.station1.algorithm_root)
        script = station1_root / "station1_cover_classifier_router.py"
        if not script.is_file():
            issues.append(_missing_asset_issue("S1_ALGORITHM_SCRIPT_MISSING", script))
        from .pipeline.hole_detector import validate_hole_package

        for code, project, configured_path in (
            ("S1_TOP1_MODEL_INVALID", "top1", config.station1.top1_model_package),
            ("S1_TOP2_MODEL_INVALID", "top2", config.station1.top2_model_package),
        ):
            package = resolve_release_path(config_path, configured_path)
            try:
                validate_hole_package(package, project)
            except RuntimeError as exc:
                issues.append(PreflightIssue(code, str(exc), True))
        mvs_root = resolve_release_path(config_path, config.station1.mvs_import_dir)
        mvs_module = mvs_root / "MvCameraControl_class.py"
        if not mvs_module.is_file():
            issues.append(_missing_asset_issue("S1_MVS_IMPORT_MISSING", mvs_module))
    if config.station2.enabled:
        station2_root = resolve_release_path(config_path, config.station2.algorithm_root)
        for code, name in (
            ("S2_ALGORITHM_SCRIPT_MISSING", "cover_detector.py"),
            ("S2_CONFIG1_MISSING", "config1.json"),
            ("S2_CONFIG2_MISSING", "config2.json"),
        ):
            path = station2_root / name
            if not path.is_file():
                issues.append(_missing_asset_issue(code, path))
    return issues
