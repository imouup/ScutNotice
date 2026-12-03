"""Public RSS and JSON API; authenticated administration."""
import os
import re
import sqlite3
from datetime import datetime
from email.utils import format_datetime
from hmac import compare_digest
from html import escape
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlsplit
from xml.etree import ElementTree as XML

from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory, url_for
from soupsieve import SelectorSyntaxError, compile as css_compile
from werkzeug.exceptions import HTTPException

from .sources import BUILTINS, TAG_NAMES, SourceError, fetch_notices, safe_link
from .store import Store

ROOT = Path(__file__).resolve().parents[1]
TAGS = {ident: tuple(str(tag) for tag in tags) for ident, _, _, _, tags, _ in BUILTINS}
SOURCE_ID = re.compile(r"[a-z][a-z0-9_-]{1,39}")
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


def publish_source(row):
    return {
        "id": row["id"], "name": row["label"], "refreshEnabled": bool(row["enabled"]),
        "intervalMinutes": row["interval_minutes"], "lastSuccessfulFetchAt": row["last_success"],
        "lastNewNoticeAt": row["last_new"], "feeds": [
            {"tag": tag, "name": TAG_NAMES[tag], "url": url_for("rss", ident=row["id"], ident_file=row["id"], tag=tag)}
            for tag in TAGS.get(row["id"], ("0",))],
    }


def create_app(settings=None, store=None, preview_fetch=fetch_notices):
    settings = read_settings() if settings is None else settings
    store = store or Store(settings["database"])
    store.initialize()
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
    app.json.ensure_ascii = False
    preview_slot = BoundedSemaphore(1)

    def error(code, message):
        return jsonify(error=message), code

    def authorize():
        if not settings["admin_password"]:
            return error(503, "管理员后台未配置")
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

    @app.get("/rss/<ident>/<ident_file>_<tag>.rss")
    def rss(ident, ident_file, tag):
        if ident_file != ident or tag not in TAGS.get(ident, ("0",)):
            abort(404)
        source = store.source(ident)
        if not source:
            abort(404)
        entries = store.notices(ident, None if tag == "0" else tag, limit=500)
        response = Response(feed_xml(source, entries), mimetype="application/rss+xml")
        response.headers["Cache-Control"] = "public, max-age=60"
        response.add_etag()
        return response.make_conditional(request)

    @app.get("/api/v1/sources")
    def public_sources():
        resp = jsonify(items=[publish_source(row) for row in store.sources()])
        resp.headers["Cache-Control"] = "public, max-age=60"
        return resp

    @app.get("/api/v1/notices")
    def public_notices():
        ident = request.args.get("source")
        tag = request.args.get("tag")
        if ident is not None and not store.source(ident):
            return error(404, "来源不存在")
        if tag and (not ident or tag not in TAGS.get(ident, ("0",))):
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
        if (denied := authorize()) is not None:
            return denied
        return render_template("admin.html")

    @app.get("/api/admin/sources")
    def admin_sources():
        if (denied := authorize()) is not None:
            return denied
        return jsonify(items=store.sources(include_archived=True), allowedUrls=settings["source_urls"])

    def parse_plugin(data):
        if not isinstance(data, dict):
            raise ValueError("无效的 JSON 对象")
        kind, url = data.get("kind"), data.get("url")
        if kind not in ("rss", "html"):
            raise ValueError("请选择 RSS / Atom 或网页列表适配器")
        if not safe_link(url) or url not in settings["source_urls"]:
            raise ValueError("请选择部署配置中已批准的地址")
        if urlsplit(url).scheme != "https" or urlsplit(url).fragment:
            raise ValueError("来源必须使用无片段的 HTTPS 地址")
        options = data.get("options", {})
        if kind == "html":
            if not isinstance(options, dict):
                raise ValueError("页面来源需要 CSS 选择器")
            options = {key: options.get(key) for key in ("row", "link", "title", "date")}
            labels = {"row": "通知条目", "link": "链接", "title": "标题", "date": "日期"}
            for key, value in options.items():
                if key == "date" and value in (None, ""):
                    continue
                if not isinstance(value, str) or not 1 <= len(value.strip()) <= 200:
                    raise ValueError(f"「{labels[key]}」选择器应为 1–200 字")
                try:
                    css_compile(value)
                except SelectorSyntaxError:
                    raise ValueError(f"「{labels[key]}」CSS 选择器无效") from None
        else:
            options = {}
        return kind, url, options

    @app.post("/api/admin/preview")
    def preview():
        if (denied := authorize()) is not None:
            return denied
        try:
            kind, url, options = parse_plugin(request.get_json(silent=True))
        except ValueError as exc:
            return error(400, str(exc))
        if not preview_slot.acquire(blocking=False):
            return error(429, "已有来源正在试抓，请稍后再试")
        try:
            items = preview_fetch({"id": "preview", "kind": kind, "url": url, "options": options},
                                  settings | {"preview": True, "campus_proxy": None, "legacy_tls": False})
        except SourceError as exc:
            return error(422, str(exc))
        except Exception:
            # Do not leak upstream payloads, addresses, or exception bodies.
            return error(502, "无法连接或解析该来源，请检查地址及页面格式")
        finally:
            preview_slot.release()
        return jsonify(count=len(items), items=[
            {"title": item["title"][:300], "publishedAt": item["publishedAt"],
             "url": item["url"] if len(item["url"]) <= 2048 else None}
            for item in items[:5]
        ])

    @app.post("/api/admin/sources")
    @app.post("/api/admin/sources/<edit_id>/edit")
    def create_source(edit_id=None):
        if (denied := authorize()) is not None:
            return denied
        data = request.get_json(silent=True)
        try:
            kind, url, options = parse_plugin(data)
        except ValueError as exc:
            return error(400, str(exc))
        ident, title, interval = edit_id or data.get("id"), data.get("label"), data.get("interval")
        if not isinstance(ident, str) or not SOURCE_ID.fullmatch(ident):
            return error(400, "来源 ID 需为 2–40 位小写字母、数字、下划线或连字符，以字母开头")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
            return error(400, "名称限 1–80 字")
        if type(interval) is not int or not 5 <= interval <= 10080:
            return error(400, "间隔限 5–10080 分钟")
        if edit_id is not None:
            if not store.update_plugin(ident, title.strip(), kind, url, interval, options):
                return error(409, "只能编辑未归档的自定义来源")
            return jsonify(id=ident)
        try:
            store.add(ident, title.strip(), kind, url, interval, options)
        except sqlite3.IntegrityError:
            return error(409, "来源 ID 已存在，可恢复已归档来源")
        return jsonify(id=ident), 201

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
        status = store.configure(ident, action, interval)
        if status == "not_found":
            return error(404, "来源不存在")
        if status == "builtin":
            return error(409, "内置来源只能暂停，不能归档")
        if status in ("paused", "archived"):
            return error(409, "先启用或恢复来源")
        return jsonify(status=status), 202 if action == "refresh" else 200

    return app
