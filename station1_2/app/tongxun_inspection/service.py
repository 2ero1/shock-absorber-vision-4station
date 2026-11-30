from __future__ import annotations

import argparse
import logging
import signal
import sys
from datetime import date
from pathlib import Path

from .config import (
    check_runtime_assets,
    load_runtime_config,
    resolve_release_path,
)
from .http_api import create_http_server
from .runtime import InspectionRuntimeService


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "runtime.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="减震器双工位无界面HTTP服务")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--host", default=None, help="覆盖service.bind_host")
    parser.add_argument("--port", type=int, default=None, help="覆盖service.port")
    parser.add_argument("--check-config", action="store_true")
    return parser.parse_args()


def configure_logging(config_path: Path) -> Path:
    config = load_runtime_config(config_path)
    directory = resolve_release_path(config_path, config.logging.directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"service-{date.today().isoformat()}.log"
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not root.handlers:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(formatter)
        root.addHandler(console)
        file_handler = logging.FileHandler(target, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    return target


def main() -> int:
    args = parse_args()
    config_path = args.config.resolve()
    try:
        config = load_runtime_config(config_path)
        log_path = configure_logging(config_path)
        issues = check_runtime_assets(config, config_path)
    except Exception as exc:
        print(f"后台服务配置加载失败：{type(exc).__name__}：{exc}", file=sys.stderr)
        return 1

    for issue in issues:
        level = "阻断" if issue.blocking else "提示"
        logging.getLogger(__name__).log(
            logging.ERROR if issue.blocking else logging.WARNING,
            "[%s] %s: %s",
            level,
            issue.code,
            issue.message,
        )
    if any(issue.blocking for issue in issues):
        return 1

    host = args.host or config.service.bind_host
    port = args.port if args.port is not None else config.service.port
    if host != "127.0.0.1":
        print("后台HTTP服务只允许绑定127.0.0.1", file=sys.stderr)
        return 1
    if not 1 <= port <= 65535:
        print("后台HTTP服务端口必须在1到65535之间", file=sys.stderr)
        return 1
    if args.check_config:
        print(f"配置有效：{config_path}")
        print(f"HTTP地址：http://{host}:{port}/api/v1/health")
        print(f"服务日志：{log_path}")
        return 0

    runtime_service = InspectionRuntimeService(config_path)
    try:
        server = create_http_server(runtime_service, host, port)
    except OSError as exc:
        logging.getLogger(__name__).error(
            "HTTP端口监听失败：http://%s:%s，%s：%s",
            host,
            port,
            type(exc).__name__,
            exc,
        )
        runtime_service.close()
        return 1

    def request_shutdown(_signum: int, _frame: object) -> None:
        server.request_shutdown()

    signal.signal(signal.SIGINT, request_shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_shutdown)
    runtime_service.start_event_pump()
    logger = logging.getLogger(__name__)
    logger.info("无界面HTTP服务已启动：http://%s:%s", host, port)
    logger.info("等待.NET调用POST /api/v1/runtime/start启动检测运行时")
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        logger.info("无界面HTTP服务正在停止")
        server.server_close()
        runtime_service.close()
        logger.info("无界面HTTP服务已停止，相机和端口已释放")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

