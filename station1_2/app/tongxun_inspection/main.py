from __future__ import annotations

import argparse
from pathlib import Path
import tkinter as tk

from .config import check_runtime_assets, load_runtime_config
from .gui import InspectionApp


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "runtime.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="减震器双工位实时检测")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--check-config", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = load_runtime_config(args.config)
    if args.check_config:
        print(f"配置有效：{args.config.resolve()}")
        print(f"输出目录：{config.output_root}")
        print(f"工位二算法：{config.station2.algorithm}")
    issues = check_runtime_assets(config, args.config)
    for issue in issues:
        level = "阻断" if issue.blocking else "提示"
        print(f"[{level}] {issue.code}: {issue.message}")
    if any(issue.blocking for issue in issues):
        return 1
    if args.check_config:
        return 0
    root = tk.Tk()
    InspectionApp(root, args.config)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

