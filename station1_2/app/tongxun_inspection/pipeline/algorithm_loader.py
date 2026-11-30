from __future__ import annotations

"""Read-only loader for externally supplied algorithm modules."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def load_module_readonly(script_path: Path | str, module_name: str) -> ModuleType:
    path = Path(script_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"算法文件不存在：{path}")
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载算法文件：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    parent = str(path.parent)
    inserted = parent not in sys.path
    if inserted:
        sys.path.insert(0, parent)
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    finally:
        if inserted and sys.path and sys.path[0] == parent:
            sys.path.pop(0)
    return module

