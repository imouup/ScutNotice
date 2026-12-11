import argparse
import logging
import os
from pathlib import Path
from threading import Event, Thread

from waitress import serve

from .engine import migrate, work
from .source_plugins import Registry
from .store import Store
from .web import create_app, read_settings


def main():
    parser = argparse.ArgumentParser(prog="python -m scutnotice")
    commands = parser.add_subparsers(dest="command", required=True)
    prod = commands.add_parser("serve", help="启动 HTTP 服务与定时抓取")
    prod.add_argument("--host", default="127.0.0.1")
    prod.add_argument("--port", default=8080, type=int)
    prod.add_argument("--no-worker", action="store_true")
    commands.add_parser("worker", help="仅运行定时抓取")
    migration = commands.add_parser("migrate", help="导入旧 data 目录，不联网")
    migration.add_argument("legacy_dir", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO)
    settings = read_settings()
    store = Store(settings["database"])
    store.initialize()
    registry = Registry(settings)
    if args.command == "migrate":
        if not args.legacy_dir.is_dir():
            parser.error("旧 data 目录不存在")
        try:
            print(f"已导入 {migrate(store, args.legacy_dir)} 条新记录")
        except ValueError as exc:
            parser.error(str(exc))
    elif args.command == "worker":
        work(store, settings, registry=registry)
    else:
        app = create_app(settings, store, registry=registry)
        stop = Event()
        if not args.no_worker:
            Thread(target=work, args=(store, settings, stop, registry), daemon=True).start()
        try:
            serve(app, host=args.host, port=args.port)
        finally:
            stop.set()


if __name__ == "__main__":
    main()
