"""Launch MapsLead AI with uvicorn. Usage: python run.py [--host 127.0.0.1] [--port 8000]."""
from __future__ import annotations

import argparse
import logging

import uvicorn


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MapsLead AI Web 服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument(
        "--log-level",
        default="info",
        choices=["critical", "error", "warning", "info", "debug", "trace"],
        help="uvicorn 日志级别（默认 info）",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    print(f"MapsLead AI 启动中：http://{display_host}:{args.port}  （API 文档：http://{display_host}:{args.port}/docs）", flush=True)
    print("提示：离线演示模式无需联网；真实抓取需要能访问 Google Maps。", flush=True)
    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level=args.log_level)


if __name__ == "__main__":
    main()
