"""Migrate supported JSON configuration into a new portable-release template."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any


CONFIG_FILES = (
    Path("config/runtime.json"),
    Path("config/ftp_credentials.json"),
    Path("external/station1_algorithm/config1.json"),
    Path("external/station1_algorithm/config2.json"),
    Path("external/station2_algorithm/config1.json"),
    Path("external/station2_algorithm/config2.json"),
)
STATION2_CONFIG1_LEGACY_DEFAULTS = {
    "small_radius_min_px": 26,
    "small_radius_max_px": 38,
    "min_arc_coverage": 0.55,
}
STATION2_CONFIG1_FIELD_CALIBRATION = {
    "small_radius_min_px": 26,
    "small_radius_max_px": 38,
    "min_arc_coverage": 0.18,
}
PROTECTED_RUNTIME_PATHS = (
    ("station1", "algorithm_root"), ("station1", "top1_model_package"),
    ("station1", "top2_model_package"), ("station1", "mvs_import_dir"),
    ("station2", "algorithm_root"), ("plc", "mode"),
    ("plc", "bind_host"), ("plc", "port"), ("plc", "unit_id"),
    ("plc", "station1", "trigger_address"),
    ("plc", "station1", "result_address"),
    ("plc", "station2", "trigger_address"),
    ("plc", "station2", "result_address"),
    ("plc", "station2", "angle_address"),
)
PROTECTED_ALGORITHM_PATHS = {
    Path("external/station2_algorithm/config1.json"): (
        ("edge", "small_radius_min_px"),
        ("edge", "small_radius_max_px"),
        ("edge", "min_arc_coverage"),
        ("edge", "preferred_min_arc_coverage"),
        ("edge", "max_fit_rms_px"),
        ("edge", "max_axis_ratio"),
        ("edge", "max_candidate_center_offset_from_patch_center_px"),
        ("feature_intensity_validation", "score_full_bright_inner_contrast"),
        ("feature_intensity_validation", "score_weight_bright_inner_contrast"),
        ("feature_intensity_validation", "min_bright_inner_contrast"),
        ("feature_intensity_validation", "bright_circle_fit_rescue_enabled"),
        ("feature_intensity_validation", "bright_circle_fit_rescue_max_fit_rms_px"),
        ("feature_intensity_validation", "bright_circle_fit_rescue_min_arc_coverage"),
        ("feature_intensity_validation", "bright_circle_fit_rescue_max_axis_ratio"),
        ("feature_intensity_validation", "bright_circle_fit_rescue_min_contrast"),
        ("edge", "score_weight_radius"),
        ("edge", "score_weight_fit"),
    ),
}
RELEASE_REPLACED_ALGORITHM_FILES = {
    # Station 1 configuration was restructured/calibrated in the current
    # release.  Merging an old file can restore removed thresholds or geometry
    # and make the classifier run a different algorithm than the shipped code.
    Path("external/station1_algorithm/config1.json"),
    Path("external/station1_algorithm/config2.json"),
    # Top2's center-search contract changed from the removed
    # inner_dark_component mode to image_center_offset.  Merging an old file
    # here can silently restore an unsupported mode, so the release template
    # is authoritative for this complete algorithm configuration.
    Path("external/station2_algorithm/config2.json"),
}


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class MigrationRequest:
    old_install_root: Path
    new_install_root: Path
    new_data_root: Path
    new_template_root: Path
    backup_root: Path
    detected_ftp_tool: Path | None = None
    old_data_root: Path | None = None


def _field(path: tuple[str, ...]) -> str:
    return ".".join(path) or "<root>"


def _json_type(value: object) -> type:
    if isinstance(value, bool):
        return bool
    if isinstance(value, (int, float)):
        return float
    return type(value)


def merge_compatible(
    template: object, old: object, path: tuple[str, ...] = ()
) -> tuple[object, list[dict]]:
    """Keep template shape while taking old fields of compatible JSON type."""
    if isinstance(template, dict):
        merged = copy.deepcopy(template)
        events: list[dict] = []
        if not isinstance(old, dict):
            return merged, [{"field": _field(path), "reason": "type-mismatch"}]
        for key, old_value in old.items():
            child = (*path, key)
            if key not in template:
                events.append({"field": _field(child), "reason": "removed"})
                continue
            merged[key], child_events = merge_compatible(template[key], old_value, child)
            events.extend(child_events)
        return merged, events
    if isinstance(template, list):
        if isinstance(old, list):
            return copy.deepcopy(old), [{"field": _field(path), "reason": "merged"}]
        return copy.deepcopy(template), [{"field": _field(path), "reason": "type-mismatch"}]
    if _json_type(template) is _json_type(old):
        return copy.deepcopy(old), [{"field": _field(path), "reason": "merged"}]
    return copy.deepcopy(template), [{"field": _field(path), "reason": "type-mismatch"}]


def _replace_root(value: str, old_root: Path | None, new_root: Path) -> str | None:
    if old_root is None:
        return None
    old_text = str(old_root).replace("/", "\\").rstrip("\\")
    candidate = value.replace("/", "\\")
    if candidate.casefold() == old_text.casefold():
        return str(new_root)
    prefix = old_text + "\\"
    if candidate.casefold().startswith(prefix.casefold()):
        return str(new_root / Path(candidate[len(prefix) :]))
    return None


def remap_rooted_strings(
    value: object, old_install: Path, new_install: Path,
    old_data: Path | None, new_data: Path,
) -> object:
    """Map every nested string rooted under an old installation or data root."""
    if isinstance(value, dict):
        return {key: remap_rooted_strings(item, old_install, new_install, old_data, new_data)
                for key, item in value.items()}
    if isinstance(value, list):
        return [remap_rooted_strings(item, old_install, new_install, old_data, new_data)
                for item in value]
    if isinstance(value, str):
        return (_replace_root(value, old_data, new_data)
                or _replace_root(value, old_install, new_install) or value)
    return value


def _remap_events(value: object, request: MigrationRequest, path: tuple[str, ...] = ()) -> tuple[object, list[dict]]:
    if isinstance(value, dict):
        output: dict[str, object] = {}
        events: list[dict] = []
        for key, item in value.items():
            output[key], child_events = _remap_events(item, request, (*path, key))
            events.extend(child_events)
        return output, events
    if isinstance(value, list):
        output: list[object] = []
        events: list[dict] = []
        for index, item in enumerate(value):
            changed, child_events = _remap_events(item, request, (*path, str(index)))
            output.append(changed)
            events.extend(child_events)
        return output, events
    changed = remap_rooted_strings(value, request.old_install_root, request.new_install_root,
                                   request.old_data_root, request.new_data_root)
    if changed != value:
        return changed, [{"field": _field(path), "from": value, "to": changed}]
    return value, []


def _upgrade_station2_field_calibration(
    relative: Path, value: object
) -> tuple[object, list[str]]:
    if relative != Path("external/station2_algorithm/config1.json") or not isinstance(value, dict):
        return value, []
    edge = value.get("edge")
    if not isinstance(edge, dict):
        return value, []
    if all(edge.get(key) == old for key, old in STATION2_CONFIG1_LEGACY_DEFAULTS.items()):
        updated = copy.deepcopy(value)
        updated["edge"].update(STATION2_CONFIG1_FIELD_CALIBRATION)
        return updated, ["检测到旧版工位2型号一默认参数，已应用当前发布参数（26/38/0.18）"]
    return value, []


def _restore_release_owned_algorithm_fields(
    relative: Path,
    candidate: object,
    template: dict[str, Any],
    merge_events: list[dict],
) -> object:
    if not isinstance(candidate, dict):
        return candidate
    for path in PROTECTED_ALGORITHM_PATHS.get(relative, ()):
        try:
            release_value = _get(template, path)
        except MigrationError:
            # Compatibility fixtures and very old templates may not expose
            # this release-owned field.  There is nothing to protect there.
            continue
        _set(candidate, path, copy.deepcopy(release_value))
        field_name = _field(path)
        matching_event = next(
            (event for event in merge_events if event.get("field") == field_name),
            None,
        )
        if matching_event is None:
            merge_events.append({"field": field_name, "reason": "release-protected"})
        else:
            matching_event["reason"] = "release-protected"
    return candidate


def _get(value: dict[str, Any], path: tuple[str, ...]) -> object:
    current: object = value
    for key in path:
        if not isinstance(current, dict) or key not in current:
            raise MigrationError(f"Template is missing required field {_field(path)}")
        current = current[key]
    return current


def _set(value: dict[str, Any], path: tuple[str, ...], replacement: object) -> None:
    current = value
    for key in path[:-1]:
        child = current.get(key)
        if not isinstance(child, dict):
            raise MigrationError(f"Template is missing required field {_field(path)}")
        current = child
    if path[-1] not in current:
        raise MigrationError(f"Template is missing required field {_field(path)}")
    current[path[-1]] = replacement


def _runtime_data_paths(root: Path) -> dict[tuple[str, ...], str]:
    return {
        ("data_root",): str(root),
        ("output_root",): str(root / "results"),
        ("station2", "incoming_dir"): str(root / "picture" / "station2" / "incoming"),
        ("station2", "processing_dir"): str(root / "picture" / "station2" / "processing"),
        ("station2", "error_dir"): str(root / "picture" / "station2" / "error"),
        ("logging", "directory"): str(root / "logs"),
    }


def _old_ftp_tool(old: dict[str, Any]) -> str | None:
    ftp = old.get("ftp")
    value = ftp.get("server_tool") if isinstance(ftp, dict) else None
    return value if isinstance(value, str) and value else None


def _apply_ftp_tool(migrated: dict[str, Any], template: dict[str, Any], old: dict[str, Any], request: MigrationRequest) -> list[str]:
    template_value = _get(template, ("ftp", "server_tool"))
    if not isinstance(template_value, str):
        raise MigrationError("Template ftp.server_tool must be a string")
    warnings: list[str] = []
    selected = None
    if request.detected_ftp_tool is not None:
        if request.detected_ftp_tool.is_file():
            selected = str(request.detected_ftp_tool)
        else:
            warnings.append("Detected FTP tool does not exist; it was not used")
    if selected is None:
        old_tool = _old_ftp_tool(old)
        if old_tool and Path(old_tool).is_file():
            selected = remap_rooted_strings(
                old_tool,
                request.old_install_root,
                request.new_install_root,
                request.old_data_root,
                request.new_data_root,
            )
            if not isinstance(selected, str):
                raise MigrationError("FTP tool path migration did not produce a string")
        elif old_tool:
            warnings.append("Old FTP tool does not exist; template value was retained")
    _set(migrated, ("ftp", "server_tool"), selected or template_value)
    return warnings


def _runtime_migration(template: dict[str, Any], old: dict[str, Any], request: MigrationRequest) -> tuple[dict[str, Any], list[dict], list[dict], list[str]]:
    merged, events = merge_compatible(template, old, ())
    if not isinstance(merged, dict):
        raise MigrationError("Runtime template must be a JSON object")
    migrated, remapped = _remap_events(merged, request)
    if not isinstance(migrated, dict):
        raise MigrationError("Runtime migration did not produce an object")
    for path in PROTECTED_RUNTIME_PATHS:
        _set(migrated, path, copy.deepcopy(_get(template, path)))
    for path, forced in _runtime_data_paths(request.new_data_root).items():
        _set(migrated, path, forced)
    warnings = _apply_ftp_tool(migrated, template, old, request)
    return migrated, events, remapped, warnings


def migrate_runtime(template: dict, old: dict, request: MigrationRequest) -> dict:
    """Pure runtime migration entry point used by installer integration."""
    migrated, _, _, _ = _runtime_migration(template, old, request)
    return migrated


def _ftp_migration(template: dict[str, Any], old: dict[str, Any], request: MigrationRequest) -> tuple[dict[str, Any], list[dict], list[dict]]:
    merged, events = merge_compatible(template, old, ())
    migrated, remapped = _remap_events(merged, request)
    if not isinstance(migrated, dict):
        raise MigrationError("FTP template must be a JSON object")
    _set(migrated, ("save_path",), str(request.new_data_root / "picture" / "station2" / "incoming"))
    return migrated, events, remapped


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise MigrationError(f"Invalid JSON in {path}: {error}") from error
    if not isinstance(value, dict):
        raise MigrationError(f"JSON root in {path} must be an object")
    return value


def _atomic_write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _references_root(value: object, root: Path | None) -> bool:
    if isinstance(value, dict):
        return any(_references_root(item, root) for item in value.values())
    if isinstance(value, list):
        return any(_references_root(item, root) for item in value)
    return isinstance(value, str) and _replace_root(value, root, root or Path(".")) is not None


def _make_backup_dir(root: Path) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = root / timestamp
    suffix = 1
    while candidate.exists():
        candidate = root / f"{timestamp}-{suffix}"
        suffix += 1
    candidate.mkdir(parents=True)
    return candidate


def migrate(request: MigrationRequest) -> Path:
    """Parse all sources, then back up and atomically write the migrated set."""
    sources: dict[Path, dict[str, Any]] = {}
    templates: dict[Path, dict[str, Any]] = {}
    warnings: list[str] = []
    for relative in CONFIG_FILES:
        source = request.old_install_root / relative
        if not source.is_file():
            warnings.append(f"Source config is absent and was not migrated: {relative}")
            continue
        sources[relative] = _load_json(source)
        target = request.new_template_root / relative
        if not target.is_file():
            raise MigrationError(f"New template is missing required file: {target}")
        templates[relative] = _load_json(target)

    old_runtime = sources.get(Path("config/runtime.json"))
    old_data = old_runtime.get("data_root") if old_runtime else None
    if isinstance(old_data, str) and old_data:
        candidate = Path(old_data)
        if not candidate.is_absolute():
            candidate = request.old_install_root / candidate
        request = replace(request, old_data_root=candidate.resolve())
    elif old_runtime is not None:
        warnings.append("Old runtime data_root is absent or invalid; data-root remapping was skipped")

    migrated: dict[Path, dict[str, Any]] = {}
    events: dict[Path, tuple[list[dict], list[dict], list[str]]] = {}
    for relative, old in sources.items():
        template = templates[relative]
        if relative == Path("config/runtime.json"):
            value, merged, remapped, file_warnings = _runtime_migration(template, old, request)
        elif relative == Path("config/ftp_credentials.json"):
            value, merged, remapped = _ftp_migration(template, old, request)
            file_warnings = []
        elif relative in RELEASE_REPLACED_ALGORITHM_FILES:
            merged = merge_compatible(template, old, ())[1]
            merged = [dict(item, reason="release-replaced") for item in merged]
            value, remapped = _remap_events(copy.deepcopy(template), request)
            file_warnings = [
                "旧算法配置未迁移，已使用当前发布版模板；旧文件已备份"
            ]
        else:
            candidate, merged = merge_compatible(template, old, ())
            candidate = _restore_release_owned_algorithm_fields(
                relative, candidate, template, merged
            )
            candidate, calibration_warnings = _upgrade_station2_field_calibration(relative, candidate)
            value, remapped = _remap_events(candidate, request)
            if not isinstance(value, dict):
                raise MigrationError(f"Algorithm migration did not produce an object: {relative}")
            file_warnings = calibration_warnings
        migrated[relative] = value
        events[relative] = (merged, remapped, file_warnings)

    # The credential file is the field-authoritative FTP account.  Keep its
    # username and port aligned with runtime.json so the post-migration
    # firewall/configuration phase cannot overwrite the migrated account.
    runtime_value = migrated.get(Path("config/runtime.json"))
    ftp_value = migrated.get(Path("config/ftp_credentials.json"))
    if runtime_value is not None and ftp_value is not None:
        username = ftp_value.get("username")
        port = ftp_value.get("port")
        if not isinstance(username, str) or not username:
            raise MigrationError("Migrated FTP username must be a non-empty string")
        if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
            raise MigrationError("Migrated FTP port must be an integer from 1 to 65535")
        _set(runtime_value, ("ftp", "username"), username)
        _set(runtime_value, ("ftp", "listen_port"), port)

    data_root_changed = (
        request.old_data_root is not None
        and request.old_data_root != request.new_data_root
    )
    residual = [str(relative) for relative, value in migrated.items()
                if _references_root(value, request.old_install_root)
                or (data_root_changed
                    and _references_root(value, request.old_data_root))]
    backup_dir = _make_backup_dir(request.backup_root)
    report: dict[str, Any] = {
        "source_install_root": str(request.old_install_root),
        "target_template_root": str(request.new_template_root),
        "backup_root": str(backup_dir), "files": [], "warnings": warnings,
    }
    for relative in sources:
        source = request.old_install_root / relative
        backup = backup_dir / relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, backup)
        merged, remapped, file_warnings = events[relative]
        report["files"].append({
            "source": str(relative), "target": str(relative),
            "source_sha256": _sha256(source), "target_sha256": None,
            "merged": [item for item in merged if item["reason"] == "merged"],
            "ignored": [item for item in merged if item["reason"] != "merged"],
            "remapped": remapped, "warnings": file_warnings,
        })
    report_path = backup_dir / "migration-report.json"
    if residual:
        report["warnings"].append("Old root remains in migrated fields: " + ", ".join(residual))
        _atomic_write(report_path, report)
        raise MigrationError(report["warnings"][-1])
    for relative, value in migrated.items():
        target = request.new_template_root / relative
        _atomic_write(target, value)
        next(item for item in report["files"] if item["source"] == str(relative))["target_sha256"] = _sha256(target)
    _atomic_write(report_path, report)
    return report_path


def _path(value: str) -> Path:
    return Path(value).resolve()


def parse_arguments(argv: list[str] | None = None) -> MigrationRequest:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-install-root", required=True, type=_path)
    parser.add_argument("--new-install-root", required=True, type=_path)
    parser.add_argument("--new-data-root", required=True, type=_path)
    parser.add_argument("--new-template-root", required=True, type=_path)
    parser.add_argument("--backup-root", required=True, type=_path)
    parser.add_argument("--detected-ftp-tool", default="")
    arguments = parser.parse_args(argv)
    return MigrationRequest(
        arguments.old_install_root, arguments.new_install_root, arguments.new_data_root,
        arguments.new_template_root, arguments.backup_root,
        _path(arguments.detected_ftp_tool) if arguments.detected_ftp_tool else None,
    )


def _emit_migration_event(level: str, message: object, *, error: bool = False) -> None:
    rendered = str(message).replace("\r", " ").replace("\n", " ").strip()
    print(
        f"MIGRATION:{level.upper()}:{rendered}",
        file=sys.stderr if error else sys.stdout,
        flush=True,
    )


def _emit_migration_report(report_path: Path) -> None:
    report = _load_json(report_path)
    for warning in report.get("warnings", []):
        _emit_migration_event("WARNING", warning)
    for entry in report.get("files", []):
        source = entry.get("source", "<unknown>")
        for merged in entry.get("merged", []):
            _emit_migration_event(
                "INFO", f"{source} 已迁移字段 {merged.get('field', '<unknown>')}"
            )
        for ignored in entry.get("ignored", []):
            _emit_migration_event(
                "WARNING",
                f"{source} 已忽略字段 {ignored.get('field', '<unknown>')}"
                f"（{ignored.get('reason', 'unknown')}）",
            )
        for remapped in entry.get("remapped", []):
            _emit_migration_event(
                "INFO",
                f"{source} 已改写路径字段 {remapped.get('field', '<unknown>')}："
                f"{remapped.get('from', '')} -> {remapped.get('to', '')}",
            )
        for warning in entry.get("warnings", []):
            _emit_migration_event("WARNING", f"{source}：{warning}")
    _emit_migration_event("INFO", f"配置迁移报告：{report_path}")


def main(argv: list[str] | None = None) -> int:
    try:
        report = migrate(parse_arguments(argv))
        _emit_migration_report(report)
    except Exception as error:
        _emit_migration_event("ERROR", error, error=True)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
