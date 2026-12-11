"""Production worker; separates upstream I/O from HTTP request handling."""
import json
import logging
import uuid
from datetime import datetime, timezone
from threading import Event

from .source_plugins import Registry, run_plugin, source_state
from .sources import SourceError, from_legacy

LOGGER = logging.getLogger(__name__)


def tick(store, settings, fetch=None, registry=None):
    registry = registry or Registry(settings)
    available_rows = store.sources(include_archived=True)
    snapshot = registry.snapshot(available_rows)
    eligible = {row["id"] for row in available_rows if row["enabled"] and not row["archived"]
                and source_state(row, snapshot, settings)[0] == "ready"}
    if not eligible:
        return False
    token = uuid.uuid4().hex
    source = store.claim(token, eligible_ids=eligible)
    if not source:
        return False
    plugin = snapshot[source["id"]]
    if source_state(source, snapshot, settings)[0] != "ready":
        store.release(source["id"], token)
        return False

    items, error = (), None
    try:
        items = fetch(source, settings) if fetch else run_plugin(plugin, source, settings)
    except SourceError as exc:
        error = str(exc) or "来源抓取失败"
    except (Exception, SystemExit) as exc:
        # Do not print exception bodies: requests often embeds URLs/proxy auth.
        name = type(exc).__name__
        LOGGER.warning("Refresh failed for %s (%s)", source["id"], name)
        error = f"连接或解析失败（{name}）"

    # Publish only results from the current content-keyed plugin. An in-flight
    # old fetch may finish, but it cannot change subscriptions after a hot swap.
    with registry.lock:
        current = registry.snapshot(store.sources(include_archived=True)).get(source["id"])
        if not current or not current.available or current.fingerprint != plugin.fingerprint:
            store.release(source["id"], token)
        else:
            store.finish(source["id"], token, items=items, error=error, feeds=plugin.feeds)
    return True


def work(store, settings, stop=None, registry=None):
    stop = stop or Event()
    registry = registry or Registry(settings)
    while not stop.is_set():
        try:
            if tick(store, settings, registry=registry):
                continue
        except Exception as exc:
            LOGGER.error("Scheduler error (%s)", type(exc).__name__)
        stop.wait(5)


def migrate(store, legacy_path):
    prepared = {}
    for source in store.sources():
        if not source["builtin"]:
            continue
        items = {}
        for suffix in ("q", "long"):
            path = legacy_path / f"{source['id']}_{suffix}.json"
            if path.is_file() and path.stat().st_size:
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    for ident, row in raw.items():
                        notice = from_legacy(source, row, ident)
                        items[notice["id"]] = notice
                except (ValueError, AttributeError, TypeError, KeyError) as exc:
                    raise ValueError(f"无法导入 {path.name}：格式不正确；未写入数据库") from exc
        prepared[source["id"]] = list(items.values())
    prior_file = legacy_path / "lastUpdated.txt"
    prior = None
    if prior_file.is_file():
        text = prior_file.read_text(encoding="utf-8").strip()
        if text:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                raise ValueError("lastUpdated.txt 必须包含时区；未写入数据库")
            prior = dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    return store.import_rows(prepared, prior)
