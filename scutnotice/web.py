"""Public RSS and JSON API; authenticated administration."""
import json
import os
import re
import time
from datetime import datetime
from email.utils import format_datetime
from hmac import compare_digest
from html import escape
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlsplit
from xml.etree import ElementTree as XML

from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory, url_for
from werkzeug.exceptions import HTTPException

from .source_plugins import LEGACY_KINDS, Registry, run_plugin, source_state
from .sources import BUILTINS, SHANGHAI, TAG_NAMES, SourceError
from .store import Store

ROOT = Path(__file__).resolve().parents[1]
FEED_LIMIT = 500
PREVIEW_PAGE_SIZE = 25
TAGS = {ident: tuple(str(tag) for tag in tags) for ident, _, _, _, tags, _ in BUILTINS}
VALID_ACTIONS = {"enable", "pause", "archive", "restore", "refresh", "interval"}


def read_settings():
    return {
        "database": Path(os.getenv("SCUTNOTICE_DB", str(ROOT / "data" / "scutnotice.sqlite3"))),
        "headers_dir": Path(os.getenv("SCUTNOTICE_HEADERS_DIR", str(ROOT / "data" / "headers"))),
        "campus_proxy": os.getenv("SCUTNOTICE_CAMPUS_PROXY"),
        "legacy_tls": os.getenv("SCUTNOTICE_MYSCUT_LEGACY_TLS") == "1",
        "admin_user": os.getenv("SCUTNOTICE_ADMIN_USER", "admin"),
        "admin_password": os.getenv("SCUTNOTICE_ADMIN_PASSWORD"),
        "source_urls": tuple(dict.fromkeys(os.getenv("SCUTNOTICE_SOURCE_URLS", "").split())),
        "plugin_dir": os.getenv("SCUTNOTICE_PLUGIN_DIR"),
    }


def xml_text(value):
    return re.sub(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", str(value))


def feed_xml(source, entries):
    root = XML.Element("rss", version="2.0")
    channel = XML.SubElement(root, "channel")
    prefix = "华南理工大学" if source["builtin"] else ""
    XML.SubElement(channel, "title").text = xml_text(prefix + source["label"])
    # Configured feed URLs may have query arguments; never echo them in public metadata.
    url = urlsplit(source["url"])
    XML.SubElement(channel, "link").text = (source["url"] if source["builtin"]
                                          else f"{url.scheme}://{url.netloc}/")
    XML.SubElement(channel, "description").text = xml_text(prefix + source["label"])
    XML.SubElement(channel, "language").text = "zh-CN"
    for entry in entries:
        item = XML.SubElement(channel, "item")
        XML.SubElement(item, "title").text = xml_text(entry["title"])
        XML.SubElement(item, "link").text = entry["url"]
        XML.SubElement(item, "guid", isPermaLink="true").text = entry["url"]
        XML.SubElement(item, "description").text = escape(xml_text(entry["title"]))
        if entry["publishedAt"]:
            date = datetime.fromisoformat(entry["publishedAt"])
            XML.SubElement(item, "pubDate").text = format_datetime(date)
    return XML.tostring(root, encoding="utf-8", xml_declaration=True)


def source_feeds(row):
    return ({tag: TAG_NAMES[tag] for tag in TAGS.get(row["id"], ("0",))}
            | json.loads(row.get("feed_tags", "{}")))


def preview_card(entry):
    # XML and HTML share the same entries; only web links are clickable in HTML.
    try:
        parsed = urlsplit(entry["url"])
        href = entry["url"] if parsed.scheme in {"http", "https"} and parsed.hostname else None
    except ValueError:
        href = None
    stamp = entry["publishedAt"]
    display = None
    if stamp:
        try:
            date = datetime.fromisoformat(stamp)
            if date.tzinfo is not None:
                display = date.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    return {"title": entry["title"], "href": href, "stamp": stamp, "displayTime": display}


def publish_source(row):
    return {
        "id": row["id"], "name": row["label"], "refreshEnabled": bool(row["enabled"]),
        "intervalMinutes": row["interval_minutes"], "lastSuccessfulFetchAt": row["last_success"],
        "lastNewNoticeAt": row["last_new"], "feeds": [
            {"tag": tag, "name": label, "url": url_for("rss", ident=row["id"], ident_file=row["id"], tag=tag)}
            for tag, label in source_feeds(row).items()],
    }


def create_app(settings=None, store=None, preview_fetch=None, registry=None):
    settings = read_settings() if settings is None else settings
    store = store or Store(settings["database"])
    store.initialize()
    registry = registry or Registry(settings)
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
    app.json.ensure_ascii = False
    preview_slot = BoundedSemaphore(1)

    def error(code, message):
        return jsonify(error=message), code

    def authorize():
        if not settings["admin_password"]:
            # Legacy clients may decode raw JSON bytes with a local code page.
            return Response(json.dumps({"error": "管理员后台未配置"}, ensure_ascii=True),
                            status=503, mimetype="application/json")
        auth = request.authorization
        if (not auth or auth.type != "basic"
                or not compare_digest((auth.username or "").encode(), settings["admin_user"].encode())
                or not compare_digest((auth.password or "").encode(), settings["admin_password"].encode())):
            return Response("需要管理员登录", status=401,
                            headers={"WWW-Authenticate": 'Basic realm="ScutNotice", charset="UTF-8"'})
        if request.method == "POST" and (not request.is_json or request.headers.get("X-ScutNotice-Admin") != "1"):
            return error(403, "此操作需要同源 JSON 请求")
        return None

    @app.after_request
    def headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if request.path == "/admin" or request.path.startswith("/api/admin/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'; form-action 'self'; "
                "style-src 'self' https://fonts.font.im https://chinese-fonts-cdn.deno.dev; "
                "font-src 'self' data: https:")
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.errorhandler(HTTPException)
    def http_error(exc):
        if request.path.startswith("/api/"):
            return error(exc.code, exc.description)
        return exc

    @app.get("/")
    def home():
        return send_from_directory(ROOT / "public", "index.html")

    @app.get("/assets/<path:path>")
    def assets(path):
        return send_from_directory(ROOT / "public" / "assets", path)

    @app.get("/<any(style.css,fetch_update_time.js,admin.js,google0026ae9632db7d65.html):path>")
    def browser_file(path):
        return send_from_directory(ROOT / "public", path)

    @app.get("/lastUpdated")
    def legacy_update():
        return jsonify(lastUpdated=store.updated())

    def feed_source(ident, ident_file, tag):
        source = store.source(ident) if ident_file == ident else None
        if not source:
            abort(404)
        label = source_feeds(source).get(tag)
        if label is None:
            abort(404)
        return source, label

    @app.get("/rss/<ident>/<ident_file>_<tag>.rss")
    def rss(ident, ident_file, tag):
        source, _ = feed_source(ident, ident_file, tag)
        entries = store.notices(ident, None if tag == "0" else tag, limit=FEED_LIMIT)
        response = Response(feed_xml(source, entries), mimetype="application/rss+xml")
        response.headers["Cache-Control"] = "public, max-age=60"
        response.add_etag()
        return response.make_conditional(request)

    @app.get("/preview")
    def rss_preview():
        raw = request.args.get("rss", "")
        try:
            parsed = urlsplit(raw)
            own_host = parsed.scheme in {"http", "https"} and parsed.netloc.lower() == request.host.lower()
            if parsed.query or parsed.fragment or ((parsed.scheme or parsed.netloc) and not own_host):
                raise ValueError
            endpoint, route = app.url_map.bind("").match(parsed.path, method="GET")
            if endpoint != "rss" or not parsed.path.startswith("/rss/"):
                raise ValueError
            page = int(request.args.get("page", "1"))
            offset = (page - 1) * PREVIEW_PAGE_SIZE
            if not 0 <= offset < FEED_LIMIT:
                raise ValueError
        except (ValueError, HTTPException):
            return render_template("rss_preview.html", error="请选择本站的 RSS 地址。"), 400
        try:
            source, label = feed_source(**route)
        except HTTPException as exc:
            if exc.code != 404:
                raise
            return render_template("rss_preview.html", error="没有这个 RSS 订阅。"), 404
        tag = route["tag"]
        rows = store.notices(source["id"], None if tag == "0" else tag,
                             limit=min(PREVIEW_PAGE_SIZE + 1, FEED_LIMIT - offset), offset=offset)
        if not rows and page > 1:
            return render_template("rss_preview.html", error="没有这一页通知。"), 404
        return render_template("rss_preview.html", source=source["label"], label=label,
                               rss_url=url_for("rss", **route), page=page,
                               has_next=len(rows) > PREVIEW_PAGE_SIZE,
                               cards=[preview_card(row) for row in rows[:PREVIEW_PAGE_SIZE]])

    @app.get("/api/v1/sources")
    def public_sources():
        resp = jsonify(items=[publish_source(row) for row in store.sources()],
                       lastFetchAt=store.latest_fetch_at())
        resp.headers["Cache-Control"] = "public, max-age=60"
        return resp

    @app.get("/api/v1/notices")
    def public_notices():
        ident = request.args.get("source")
        tag = request.args.get("tag")
        source = store.source(ident) if ident is not None else None
        if ident is not None and not source:
            return error(404, "来源不存在")
        if tag and (not source or tag not in source_feeds(source)):
            return error(400, "筛选分类时需指定匹配的来源")
        try:
            limit, offset = int(request.args.get("limit", 25)), int(request.args.get("offset", 0))
        except ValueError:
            return error(400, "分页参数必须为整数")
        if not 1 <= limit <= 100 or not 0 <= offset <= 100_000:
            return error(400, "limit 应为 1–100，offset 应为 0–100000")
        rows = store.notices(ident, None if tag in (None, "0") else tag, limit + 1, offset)
        if request.accept_mimetypes and not request.accept_mimetypes.accept_json:
            return error(406, "此接口仅提供 JSON")
        return jsonify(items=rows[:limit], limit=limit, offset=offset,
                       nextOffset=offset + limit if len(rows) > limit and offset + limit <= 100_000 else None)

    @app.get("/admin")
    def admin():
        if not settings["admin_password"]:
            return render_template("admin_unconfigured.html"), 503
        if (denied := authorize()) is not None:
            return denied
        return render_template("admin.html")

    @app.get("/api/admin/sources")
    def admin_sources():
        if (denied := authorize()) is not None:
            return denied
        stored = store.admin_overview()
        snapshot = registry.snapshot(stored)
        configured = {row["id"] for row in stored}
        for row in stored:
            row["configured"] = True
        rows = list(stored)
        for plugin in snapshot.values():
            if plugin.id in configured:
                continue
            rows.append({"id": plugin.id, "label": plugin.name, "kind": plugin.kind, "url": plugin.url,
                         "options": "{}", "enabled": False, "builtin": False, "archived": False,
                         "configured": False, "interval_minutes": plugin.interval,
                         "claimed_until": None, "last_attempt": None, "last_success": None, "last_new": None,
                         "last_count": None, "last_error": None, "lastFetch": None})
        for row in rows:
            row["pluginStatus"], row["pluginError"] = source_state(row, snapshot, settings)
            row["pluginId"] = row["id"]
        now = time.time()
        queue = {"running": [], "waiting": [], "scheduled": []}
        # Stable sort keeps SQLite rowid order for ties, just like Store.claim().
        for row in sorted(stored, key=lambda r: r["next_run"]):
            if not row["enabled"] or row["archived"]:
                continue
            if (row["claimed_until"] or 0) > now:
                queue["running"].append({"id": row["id"], "label": row["label"],
                                         "startedAt": row["last_attempt"]})
            elif row["pluginStatus"] == "ready":
                group = "waiting" if row["next_run"] <= now else "scheduled"
                queue[group].append({"id": row["id"], "label": row["label"],
                                     "dueAt": row["next_run"] or None})
        rows.sort(key=lambda row: (not bool(row["builtin"]), not row["configured"]))
        return jsonify(items=rows, fetchQueue=queue, plugins=[plugin.metadata() for plugin in snapshot.values()],
                       pluginIssues=[{"id": ident, "error": message} for ident, message in registry.issues],
                       allowedUrls=settings["source_urls"])

    def draft_source(ident, data):
        if not isinstance(data, dict):
            raise ValueError("无效的 JSON 对象")
        if not isinstance(ident, str):
            raise ValueError("请指定已安装的来源插件")
        plugin = registry.snapshot(store.sources(include_archived=True)).get(ident)
        if not plugin or not plugin.available or not plugin.configurable:
            raise ValueError("该来源插件未安装、不可用或不支持自定义配置")
        if plugin.kind in LEGACY_KINDS and plugin.url not in settings["source_urls"]:
            raise ValueError("旧来源地址不在部署白名单内")
        if (("url" in data and data["url"] != plugin.url) or ("id" in data and data["id"] != ident)
                or ("pluginId" in data and data["pluginId"] != ident)):
            raise ValueError("来源 ID 和地址由网站插件定义，不可改动")
        existing = store.source(ident)
        if existing and existing["archived"]:
            raise ValueError("归档来源需要先恢复")
        try:
            options = plugin.options(data.get("options", {}))
        except ValueError as exc:
            raise ValueError(str(exc) if plugin.kind in LEGACY_KINDS else "插件配置格式或取值不正确") from None
        except (Exception, SystemExit):
            raise ValueError("插件无法验证此配置") from None
        return plugin, options

    @app.post("/api/admin/preview")
    def preview():
        if (denied := authorize()) is not None:
            return denied
        data = request.get_json(silent=True)
        try:
            plugin, options = draft_source(data.get("pluginId") if isinstance(data, dict) else None, data)
        except ValueError as exc:
            return error(400, str(exc))
        if not preview_slot.acquire(blocking=False):
            return error(429, "已有来源正在试抓，请稍后再试")
        try:
            source = {"id": plugin.id, "kind": plugin.kind, "url": plugin.url, "options": options}
            preview_settings = settings | {"preview": True, "campus_proxy": None, "legacy_tls": False}
            items = preview_fetch(source, preview_settings) if preview_fetch else run_plugin(plugin, source, preview_settings)
            current = registry.snapshot(store.sources(include_archived=True)).get(plugin.id)
            if not current or not current.available or current.fingerprint != plugin.fingerprint:
                return error(409, "来源插件在试抓时发生变化，请刷新后重试")
        except SourceError as exc:
            return error(422, str(exc))
        except (Exception, SystemExit):
            return error(502, "无法连接或解析该来源，请检查插件和页面格式")
        finally:
            preview_slot.release()
        return jsonify(count=len(items), items=[
            {"title": item["title"][:300], "publishedAt": item["publishedAt"],
             "url": item["url"] if len(item["url"]) <= 2048 else None}
            for item in items[:5]
        ])

    @app.post("/api/admin/sources")
    def retire_generic_sources():
        if (denied := authorize()) is not None:
            return denied
        return error(410, "来源必须由部署者安装网站插件，不再支持任意网址或适配器绑定")

    @app.post("/api/admin/sources/<ident>/edit")
    def configure_site(ident):
        if (denied := authorize()) is not None:
            return denied
        data = request.get_json(silent=True)
        try:
            plugin, options = draft_source(ident, data)
        except ValueError as exc:
            return error(400, str(exc))
        interval = data.get("interval", plugin.interval)
        if type(interval) is not int or not 5 <= interval <= 10080:
            return error(400, "间隔限 5–10080 分钟")
        with registry.lock:
            current = registry.snapshot(store.sources(include_archived=True)).get(ident)
            if not current or not current.available or current.fingerprint != plugin.fingerprint:
                return error(409, "来源插件刚刚发生变化，请刷新后再试")
            result = store.save_plugin(plugin, interval, options)
        if result not in ("created", "saved"):
            return error(409, "此来源当前不可配置")
        return jsonify(id=ident, configured=True), 201 if result == "created" else 200

    @app.post("/api/admin/sources/<ident>")
    def change_source(ident):
        if (denied := authorize()) is not None:
            return denied
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get("action"), str) or body["action"] not in VALID_ACTIONS:
            return error(400, "操作无效")
        action, interval = body["action"], body.get("interval")
        if action == "interval" and (type(interval) is not int or not 5 <= interval <= 10080):
            return error(400, "间隔限 5–10080 分钟")
        if action in ("enable", "refresh"):
            row = store.source(ident)
            snapshot = registry.snapshot(store.sources(include_archived=True))
            if row and source_state(row, snapshot, settings)[0] != "ready":
                return error(409, "请先恢复可用的来源插件和配置")
        status = store.configure(ident, action, interval)
        if status == "not_found":
            return error(404, "来源不存在")
        if status == "builtin":
            return error(409, "内置来源只能暂停，不能归档")
        if status in ("paused", "archived"):
            return error(409, "先启用或恢复来源")
        return jsonify(status=status), 202 if action == "refresh" else 200

    return app
