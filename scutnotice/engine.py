"""Production worker; separates upstream I/O from HTTP request handling."""
import json
import logging
import uuid
from datetime import datetime, timezone
from threading import Event

from .sources import SourceError, fetch_notices, from_legacy

LOGGER = logging.getLogger(__name__)


def tick(store, settings, fetch=fetch_notices):
    token = uuid.uuid4().hex
    source = store.claim(token)
    if not source:
        return False
    try:
        items = fetch(source, settings)
    except SourceError as exc:
        store.finish(source["id"], token, error=str(exc))
    except Exception as exc:
        # Do not print exception bodies: requests often embeds URLs/proxy auth.
        name = type(exc).__name__
        LOGGER.warning("Refresh failed for %s (%s)", source["id"], name)
        store.finish(source["id"], token, error=f"连接或解析失败（{name}）")
    else:
        store.finish(source["id"], token, items=items)
    return True


def work(store, settings, stop=None):
    stop = stop or Event()
    while not stop.is_set():
        try:
            if tick(store, settings):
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
