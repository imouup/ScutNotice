"""Atomic, content-keyed registry of trusted, locally installed source plugins."""
import hashlib
import json
import logging
import math
import os
import re
import stat
import sys
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from threading import RLock
from types import MappingProxyType, ModuleType
from urllib.parse import urlsplit

from soupsieve import SelectorSyntaxError, compile as css_compile

from .plugin_sdk import API_VERSION, notice
from .sources import BUILTINS, TAG_NAMES, SourceError, fetch_bytes, fetch_notices, safe_link

SOURCE_ID = re.compile(r"[a-z][a-z0-9_-]{1,39}\Z")
FIELD_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?\Z")
FEED_TAG = re.compile(r"(?:0|[1-9][0-9]{0,5})\Z")
LEGACY_KINDS = {"rss", "html"}
LOGGER = logging.getLogger(__name__)

HTML_FIELDS = (
    {"key":"row", "label":"通知条目", "type":"text", "required":True, "placeholder":".notices li", "maxLength":200},
    {"key":"link", "label":"条目内的链接", "type":"text", "required":True, "placeholder":"a[href]", "maxLength":200},
    {"key":"title", "label":"条目内的标题", "type":"text", "required":True, "placeholder":"a", "maxLength":200},
    {"key":"date", "label":"条目内的日期", "type":"text", "required":False, "placeholder":"time", "maxLength":200},
)


def https_url(value):
    return safe_link(value) and len(value) <= 2048 and urlsplit(value).scheme == "https" and not urlsplit(value).fragment


def css_options(options):
    for key, val in options.items():
        if not val:
            continue
        try:
            css_compile(val)
        except SelectorSyntaxError:
            label = next(field["label"] for field in HTML_FIELDS if field["key"] == key)
            raise ValueError(f"「{label}」CSS 选择器无效") from None


def field_value(field, value):
    kind = field["type"]
    label = field["label"]
    if kind in ("text", "select") and isinstance(value, str):
        value = value.strip()
    if value is None or (kind in ("text", "select") and value == ""):
        if field["required"]:
            raise ValueError(f"请填写「{label}」")
        return None
    if kind == "text":
        if not isinstance(value, str) or len(value) > field.get("maxLength", 300):
            raise ValueError(f"「{label}」文本过长或格式有误")
    elif kind == "number":
        if (type(value) not in (int, float) or not field.get("min", -1e12) <= value <= field.get("max", 1e12)
                or not math.isfinite(value)):
            raise ValueError(f"「{label}」数字超出范围")
    elif kind == "checkbox":
        if type(value) is not bool:
            raise ValueError(f"「{label}」应为开关值")
    elif kind == "select":
        if value not in [choice["value"] for choice in field["choices"]]:
            raise ValueError(f"「{label}」不是受支持的选项")
    return value


def schema_fields(raw):
    if not isinstance(raw, list) or len(raw) > 24:
        raise ValueError("插件配置字段格式不正确")
    fields, names = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("插件配置字段无效")
        key, label, kind = item.get("key"), item.get("label"), item.get("type")
        required = item.get("required", False)
        if (not isinstance(key, str) or not FIELD_NAME.fullmatch(key) or key in names
                or not isinstance(label, str) or not 1 <= len(label.strip()) <= 64
                or kind not in ("text", "number", "checkbox", "select") or type(required) is not bool):
            raise ValueError("插件配置字段定义不正确")
        names.add(key)
        field = {"key": key, "label": label.strip(), "type": kind, "required": required}
        if isinstance(item.get("placeholder"), str):
            field["placeholder"] = item["placeholder"][:120]
        if kind == "text" and "maxLength" in item:
            length = item["maxLength"]
            if type(length) is not int or not 1 <= length <= 1000:
                raise ValueError("插件配置字段长度限制无效")
            field["maxLength"] = length
        if kind == "number":
            for bound in ("min", "max"):
                if bound in item:
                    number = item[bound]
                    if type(number) not in (int, float) or not -1e12 <= number <= 1e12:
                        raise ValueError("插件配置字段数字限制无效")
                    field[bound] = number
            if field.get("min", -1e12) > field.get("max", 1e12):
                raise ValueError("插件配置字段数字范围无效")
        if kind == "select":
            choices = item.get("choices")
            if not isinstance(choices, list) or not 1 <= len(choices) <= 40:
                raise ValueError("插件配置字段选项无效")
            unique = set()
            field["choices"] = []
            for choice in choices:
                if not isinstance(choice, dict):
                    raise ValueError("插件配置字段选项无效")
                val, lab = choice.get("value"), choice.get("label")
                if (not isinstance(val, str) or not val or val.strip() != val or len(val) > 120
                        or val in unique or not isinstance(lab, str) or not 1 <= len(lab.strip()) <= 64):
                    raise ValueError("插件配置字段选项无效")
                unique.add(val)
                field["choices"].append({"value": val, "label": lab.strip()})
        if "default" in item:
            field["default"] = field_value(field, item["default"])
        fields.append(field)
    return tuple(fields)


@dataclass(frozen=True)
class Plugin:
    id: str
    name: str
    description: str = ""
    version: str = "1.0.0"
    config_version: int = 1
    interval: int = 60
    url: str = ""
    urls: tuple = ()
    feeds: tuple = (("0", "全部通知"),)
    fields: tuple = ()
    kind: str = "community"
    fingerprint: str = ""
    fetch: object = None
    validate: object = None
    error: str = ""
    builtin: bool = False
    configurable: bool = True

    @property
    def available(self):
        return not self.error

    def metadata(self):
        return {
            "id": self.id, "name": self.name, "description": self.description, "version": self.version,
            "apiVersion": API_VERSION, "configVersion": self.config_version, "available": self.available,
            "builtin": self.builtin, "fields": self.fields, "error": self.error or None,
            "configurable": self.configurable, "selectable": self.configurable,
            "defaultIntervalMinutes": self.interval, "feeds": dict(self.feeds),
        }

    def options(self, raw):
        if not isinstance(raw, dict):
            raise ValueError("来源配置必须是 JSON 对象")
        schema = {field["key"]: field for field in self.fields}
        if set(raw).difference(schema):
            raise ValueError("已有配置包含当前插件不支持的字段，请重新保存")
        result = {}
        for field in self.fields:
            key = field["key"]
            value = field_value(field, raw.get(key, field.get("default")))
            if value is not None:
                result[key] = value
        if self.validate:
            self.validate(result)
        return result


def builtin_catalogue():
    return {ident: Plugin(id=ident, name=label, description="随 ScutNotice 提供的校园来源", url=url,
                          feeds=tuple((str(tag), TAG_NAMES[str(tag)]) for tag in tags),
                          kind=kind, fingerprint=f"builtin:{ident}", builtin=True, configurable=False)
            for ident, label, kind, url, tags, _ in BUILTINS}


def legacy_plugin(source):
    return Plugin(id=source["id"], name=source["label"], description="保留旧版已配置的来源",
                  url=source["url"], kind=source["kind"], fingerprint=f"legacy:{source['id']}:{source['kind']}",
                  fields=HTML_FIELDS if source["kind"] == "html" else (),
                  validate=css_options if source["kind"] == "html" else None)


def trusted_bytes(path, limit):
    """Read only a regular, non-link deployment file; a package is a server trust decision."""
    if not stat.S_ISREG(path.lstat().st_mode) or path.is_symlink():
        raise ValueError("插件入口必须是普通文件")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        mode = os.fstat(handle.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o022:
            raise ValueError("插件文件不可被组或其他用户写入")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("插件入口文件过大")
    return data


class ManifestError(ValueError):
    pass


def read_manifest(ident, manifest_bytes):
    try:
        meta = json.loads(manifest_bytes)
    except (ValueError, UnicodeError):
        raise ManifestError("插件清单不是有效的 JSON") from None
    if not isinstance(meta, dict) or meta.get("id") != ident:
        raise ManifestError("插件 ID 与目录名不一致")
    if type(meta.get("apiVersion")) is not int or meta["apiVersion"] != API_VERSION:
        raise ManifestError("插件 API 版本不兼容")
    name, description, version = meta.get("name"), meta.get("description", ""), meta.get("version")
    url, urls = meta.get("url"), meta.get("fetchUrls")
    interval, config_version = meta.get("defaultIntervalMinutes", 60), meta.get("configVersion", 1)
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ManifestError("插件来源名称无效")
    if not isinstance(description, str) or len(description) > 300:
        raise ManifestError("插件描述无效")
    if not isinstance(version, str) or len(version) > 70 or not VERSION.fullmatch(version):
        raise ManifestError("插件版本必须采用语义版本号")
    if (not https_url(url) or not isinstance(urls, list) or not 1 <= len(urls) <= 20
            or any(not https_url(value) for value in urls)):
        raise ManifestError("插件需要明确列出允许抓取的 HTTPS 地址")
    if type(interval) is not int or not 5 <= interval <= 10080 or type(config_version) is not int or not 1 <= config_version <= 2_147_483_647:
        raise ManifestError("默认抓取间隔或配置版本无效")
    try:
        fields = schema_fields(meta.get("fields", []))
    except ValueError as exc:
        raise ManifestError(str(exc)) from None
    feed_names = meta.get("feeds", {})
    if not isinstance(feed_names, dict) or len(feed_names) > 20 or any(
            not FEED_TAG.fullmatch(tag) or not isinstance(label, str) or not 1 <= len(label.strip()) <= 64
            for tag, label in feed_names.items()):
        raise ManifestError("插件订阅分类无效")
    feeds = {"0": "全部通知"} | feed_names
    return name.strip(), description, version, config_version, interval, url, tuple(urls), tuple(feeds.items()), fields


def installed_plugin(ident, manifest_bytes, code_bytes, fingerprint, file):
    name, description, version, config_version, interval, url, urls, feeds, fields = read_manifest(ident, manifest_bytes)
    # The deployer has explicitly installed this reviewed server code. Do not run
    # uploaded/remote Python or expose package installation through the web app.
    module = ModuleType(f"scutnotice_local_{ident.replace('-', '_')}_{fingerprint}")
    module.__file__ = str(file)
    sys.modules[module.__name__] = module
    try:
        exec(compile(code_bytes, str(file), "exec"), module.__dict__)
    except (Exception, SystemExit) as exc:
        raise RuntimeError(f"插件入口执行失败（{type(exc).__name__}）") from None
    finally:
        sys.modules.pop(module.__name__, None)
    action, validator = getattr(module, "fetch", None), getattr(module, "validate_options", None)
    if not callable(action) or (validator is not None and not callable(validator)):
        raise ManifestError("插件必须导出 fetch(source, client)")
    return Plugin(id=ident, name=name, description=description, version=version, config_version=config_version,
                  interval=interval, url=url, urls=urls, feeds=feeds, fields=fields,
                  fingerprint=fingerprint, fetch=action, validate=validator)


class Registry:
    def __init__(self, settings):
        self.settings = settings
        path = settings.get("plugin_dir")
        self.directory = Path(path) if path else None
        self.lock = RLock()
        self.cache = {}
        self.issues = ()
        self.builtins = builtin_catalogue()

    def snapshot(self, rows=()):
        # Bind legacy rows by canonical source ID; a local package cannot hijack their feed.
        legacy = {row["id"]: legacy_plugin(row) for row in rows if row["kind"] in LEGACY_KINDS}
        fixed = self.builtins | legacy
        with self.lock:
            local = {}
            next_cache = {}
            problems = {}
            if self.directory:
                try:
                    if self.directory.is_symlink() or self.directory.stat().st_mode & 0o022:
                        raise ValueError("插件根目录不可为符号链接或被组、其他用户写入")
                    paths = sorted(self.directory.iterdir())
                except (OSError, ValueError):
                    paths = []
                for path in paths:
                    ident = path.name
                    if not SOURCE_ID.fullmatch(ident):
                        continue
                    if ident in fixed:
                        if path.is_dir():
                            problems[ident] = "该 ID 已由内置或存量来源保留，忽略同名插件"
                        continue
                    try:
                        mode = path.lstat().st_mode
                        if not stat.S_ISDIR(mode) or path.is_symlink():
                            continue
                        if mode & 0o022:
                            raise ValueError("插件目录不可被组或其他用户写入")
                        manifest = trusted_bytes(path / "manifest.json", 64 * 1024)
                        code_file = path / "plugin.py"
                        code = trusted_bytes(code_file, 512 * 1024)
                        fingerprint = hashlib.sha256(hashlib.sha256(manifest).digest() + code).hexdigest()
                        old = self.cache.get(ident)
                        if old and old[0] == fingerprint:
                            plugin = old[1]
                        else:
                            try:
                                plugin = installed_plugin(ident, manifest, code, fingerprint, code_file)
                            except ManifestError as exc:
                                plugin = Plugin(id=ident, name=ident, fingerprint=fingerprint, error=str(exc))
                            except (Exception, SystemExit) as exc:
                                plugin = Plugin(id=ident, name=ident, fingerprint=fingerprint,
                                                error=f"插件无法加载（{type(exc).__name__}）；请核对入口文件")
                        next_cache[ident] = (fingerprint, plugin)
                    except (OSError, ValueError):
                        plugin = Plugin(id=ident, name=ident, error="插件文件缺失、格式无效或权限不安全")
                    local[ident] = plugin
            self.cache = next_cache
            issues = tuple(sorted(problems.items()))
            if issues != self.issues:
                for ident, message in issues:
                    LOGGER.warning("%s: %s", ident, message)
            self.issues = issues
            return MappingProxyType(fixed | local)


def source_state(source, snapshot, settings):
    plugin = snapshot.get(source["id"])
    if not plugin:
        return "missing", "这一来源的插件未安装；已有订阅和历史仍可访问。"
    if not plugin.available:
        return "unavailable", plugin.error
    if not source.get("configured", True):
        return "unconfigured", None
    if plugin.kind in LEGACY_KINDS and plugin.url not in settings["source_urls"]:
        return "invalid_config", "旧来源地址不在部署白名单内。"
    if source.get("plugin_config_version", 1) != plugin.config_version:
        return "invalid_config", "插件的配置版本已变更，请重新核对并保存配置。"
    try:
        raw = source["options"] if isinstance(source["options"], dict) else json.loads(source["options"])
        plugin.options(raw)
    except (Exception, SystemExit):
        return "invalid_config", "旧配置与当前插件不兼容，请重新检查并保存。"
    return "ready", None


class FetchClient:
    """Plugin HTTP broker: use only exact endpoints from the reviewed manifest."""
    def __init__(self, plugin, settings, preview=False):
        self._plugin = plugin
        self._settings = settings | {"preview": preview, "source_urls": plugin.urls}
        self._remaining = 2 if preview else 8

    def get(self, url=None, *, params=None):
        if self._remaining <= 0:
            raise SourceError("插件抓取请求超出次数限制")
        self._remaining -= 1
        url = url or self._plugin.urls[0]
        return fetch_bytes({"kind": "rss"}, self._settings, "GET", url, params=params)


def run_plugin(plugin, source, settings):
    raw = source["options"] if isinstance(source["options"], dict) else json.loads(source["options"])
    source = source | {"options": plugin.options(raw)}
    if plugin.kind != "community":
        return fetch_notices(source, settings)
    public = {"id": plugin.id, "name": plugin.name, "url": plugin.url, "options": source["options"]}
    items = list(islice(plugin.fetch(public, FetchClient(plugin, settings, settings.get("preview", False))), 10001))
    if len(items) > 10000:
        raise SourceError("插件返回通知数量超限")
    tags = dict(plugin.feeds)
    output = []
    for item in items:
        row = notice(item["id"], item["title"], item["url"], item.get("publishedAt"), item.get("tag", "0"))
        if len(row["id"]) > 512 or len(row["title"]) > 1024 or len(row["url"]) > 4096:
            raise SourceError("插件返回的通知字段过长")
        if row["tag"] not in tags:
            raise SourceError("插件返回未声明的订阅分类")
        output.append(row)
    return output
