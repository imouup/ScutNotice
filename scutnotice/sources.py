"""Adapters produce normalized notices; upstream credentials never leave this layer."""
import hashlib
import re
import ssl
import time
from datetime import datetime
from urllib.parse import quote, urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from defusedxml import ElementTree
from requests.adapters import HTTPAdapter

SHANGHAI = ZoneInfo("Asia/Shanghai")
JW = "https://jw.scut.edu.cn/zhinan/cms/"
PORTAL = "https://my.scut.edu.cn/up/"
YOUTH = "https://www2.scut.edu.cn/youth/tzgg/list.htm"
ATOM = "{http://www.w3.org/2005/Atom}"
BUILTINS = [
    ("jw", "教务处教务通知", "jw", JW + "toPosts.do?category=0&tag=6", [0, 1, 2, 3, 4, 5, 6], 0),
    ("xy", "教务处学院通知", "jw", JW + "toPosts.do?category=1&tag=6", [0, 1, 2, 6], 1),
    *[("myscut_" + key, "统一门户" + caption, "myscut", PORTAL + "up/pim/allpim/getAllPimList",
       [0], caption) for key, caption in [("gw", "公务通知"), ("sw", "事务通知"),
          ("xz", "行政公文"), ("dw", "党务公文"), ("xs", "学术通知"), ("news", "校园新闻")]],
    ("youth", "校团委通知", "youth", YOUTH, [0], None),
]
BUILTIN_OPTIONS = {row[0]: row[-1] for row in BUILTINS}
TAG_NAMES = {"0": "全部通知", "1": "选课", "2": "考试", "3": "实践", "4": "交流", "5": "教师", "6": "信息"}


class SourceError(ValueError):
    pass


class LegacyTLSAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        context = ssl.create_default_context()
        context.set_ciphers("DEFAULT:@SECLEVEL=1")
        super().init_poolmanager(*args, ssl_context=context, **kwargs)


def safe_link(value):
    if not isinstance(value, str) or re.search(r"[\x00-\x20\\]", value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def fetch_bytes(source, settings, method, url, **kwargs):
    """Use fixed destinations, timeouts, and an upper bound on decoded size."""
    kind = source["kind"]
    if kind in {"rss", "html"} and url not in settings["source_urls"]:
        raise SourceError("此来源地址未列入部署白名单")
    with requests.Session() as session:
        session.trust_env = False
        if kind == "myscut" and settings["legacy_tls"]:
            session.mount("https://my.scut.edu.cn/", LegacyTLSAdapter())
        headers = {"User-Agent": "ScutNotice/2.0"}
        if kind in {"jw", "myscut", "youth"}:
            secret_file = settings["headers_dir"] / f"{kind}_headers.json"
            if secret_file.is_file():
                import json
                configured = json.loads(secret_file.read_text(encoding="utf-8"))
                # No arbitrary Host, proxy authorization, or hop-by-hop headers.
                headers.update({key: value for key, value in configured.items()
                                if key.lower() in {"cookie", "user-agent", "accept", "referer", "origin",
                                                   "authorization", "x-requested-with", "content-type",
                                                   "accept-language"} and isinstance(value, str)})
        proxy = settings["campus_proxy"] if kind in {"jw", "myscut", "youth"} else None
        proxies = {"http": proxy, "https": proxy} if proxy else {}
        preview = settings.get("preview", False)
        with session.request(method, url, headers=headers, proxies=proxies, timeout=(4, 6) if preview else (5, 12),
                             allow_redirects=False, stream=True, **kwargs) as response:
            if not 200 <= response.status_code < 300:
                raise SourceError(f"上游 HTTP {response.status_code}")
            chunks, size = [], 0
            deadline = time.monotonic() + (12 if preview else 30)
            max_bytes = (1 if preview else 4) * 1024 * 1024
            for chunk in response.iter_content(65536):
                if time.monotonic() > deadline:
                    raise SourceError("上游响应超时")
                size += len(chunk)
                if size > max_bytes:
                    raise SourceError("上游响应过大")
                chunks.append(chunk)
            return b"".join(chunks)


def published(value):
    from email.utils import parsedate_to_datetime
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, SHANGHAI).isoformat(timespec="seconds")
    if not value:
        return None
    value = str(value).strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00").replace(".", "-", 2)
                                    if re.match(r"^\d{4}\.\d{2}\.\d{2}$", value)
                                    else value.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (ValueError, TypeError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(SHANGHAI).isoformat(timespec="seconds")


def normalize(ident, title, date, tag, link):
    if ident is None or not isinstance(title, str) or not title.strip() or not safe_link(link):
        raise SourceError("上游通知缺少 ID、标题或有效链接")
    # Strip upstream markup, which must not become active markup in feed readers.
    title = BeautifulSoup(title, "html.parser").get_text(" ", strip=True)
    if not title:
        raise SourceError("上游通知标题为空")
    return {"id": str(ident), "title": title, "publishedAt": published(date), "tag": str(tag), "url": link}


def from_legacy(source, item, ident=None):
    ident = item.get("id", ident)
    if source["kind"] == "jw":
        default = JW + f"article/view.do?type=posts&id={quote(str(ident), safe='')}"
    elif source["kind"] == "myscut":
        default = PORTAL + f"view?m=up#act=up/pim/showpim&id={quote(str(ident), safe='')}"
    else:
        default = None
    return normalize(ident, item.get("title"), item.get("createTime"), item.get("tag"),
                     item.get("link") or default)


def json_rows(payload):
    import json
    data = json.loads(payload)
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        raise SourceError("上游响应缺少通知列表，可能需要更新校园登录")
    return data["list"]


def fetch_jw(source, fetch):
    rows = json_rows(fetch("POST", JW + "article/v2/findInformNotice.do", params={
        "category": BUILTIN_OPTIONS[source["id"]], "tag": 0,
        "pageNum": 1, "pageSize": 50, "keyword": "",
    }))
    return [from_legacy(source, row) for row in rows]


def fetch_myscut(source, fetch):
    rows = json_rows(fetch("POST", source["url"], json={
        "mapping": "getAllPimList", "pageNum": 1, "pageSize": 50, "PIM_TITLE": "",
        "TYPE_NAME": BUILTIN_OPTIONS[source["id"]], "BELONG_UNIT_NAME": "",
        "START_TIME": "", "END_TIME": "",
    }))
    return [from_legacy(source, {"id": row["RESOURCE_ID"], "title": row["PIM_TITLE"],
                                "createTime": row["CREATE_TIME"], "tag": row["TYPE_NAME"]}) for row in rows]


def fetch_youth(source, fetch):
    soup = BeautifulSoup(fetch("GET", source["url"]), "html.parser", from_encoding="utf-8")
    listing = soup.select_one("ul.main-list")
    if listing is None:
        raise SourceError("未找到校团委通知列表")
    items = []
    for row in listing.select("li"):
        anchor, heading, date = row.select_one("a[href]"), row.select_one(".title"), row.select_one(".date")
        if not anchor or not heading:
            raise SourceError("校团委通知页面结构已变更")
        href = urljoin(source["url"], anchor["href"])
        match = re.search(r"/([^/]+)/page\.htm$", urlsplit(href).path)
        if not match:
            raise SourceError("校团委通知链接结构已变更")
        items.append(normalize(match[1], heading.get_text(" ", strip=True),
                               date.get_text(strip=True) if date else None, "通知公告", href))
    return items


def feed_rows(data, base):
    root = ElementTree.fromstring(data)
    if root.tag == "rss" and root.find("channel") is not None:
        rows = ((item.findtext("guid"), item.findtext("link"), item.findtext("title"),
                 item.findtext("pubDate")) for item in root.findall("channel/item"))
    elif root.tag == ATOM + "feed":
        def atom_row(item):
            link = next((link.get("href") for link in item.findall(ATOM + "link")
                         if link.get("rel", "alternate") == "alternate"), None)
            return item.findtext(ATOM + "id"), link, item.findtext(ATOM + "title"), (
                item.findtext(ATOM + "published") or item.findtext(ATOM + "updated"))
        rows = (atom_row(item) for item in root.findall(ATOM + "entry"))
    else:
        raise SourceError("不支持的订阅格式；需要 RSS 2.0 或 Atom")
    return [normalize(ident or href, title, date, "0", urljoin(base, href) if href else None)
            for ident, href, title, date in rows]


def fetch_feed(source, fetch):
    return feed_rows(fetch("GET", source["url"]), source["url"])


def fetch_html(source, fetch):
    config = source["options"]
    soup = BeautifulSoup(fetch("GET", source["url"]), "html.parser")
    rows = soup.select(config["row"])
    if not rows:
        raise SourceError("找不到由选择器匹配的通知条目")
    items = []
    for row in rows:
        anchor = row.select_one(config["link"])
        heading = row.select_one(config["title"])
        date = row.select_one(config["date"]) if config.get("date") else None
        if not anchor or not anchor.get("href") or not heading:
            raise SourceError("条目缺少标题或链接，请检查选择器")
        link = urljoin(source["url"], anchor["href"])
        items.append(normalize(hashlib.sha256(link.encode()).hexdigest(), heading.get_text(" ", strip=True),
                               (date.get("datetime") or date.get_text(strip=True)) if date else None, "0", link))
    return items


ADAPTERS = {"jw": fetch_jw, "myscut": fetch_myscut, "youth": fetch_youth, "rss": fetch_feed, "html": fetch_html}


def fetch_notices(source, settings):
    def fetch(method, url, **kwargs):
        return fetch_bytes(source, settings, method, url, **kwargs)
    return ADAPTERS[source["kind"]](source, fetch)
