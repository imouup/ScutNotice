import base64
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from xml.etree import ElementTree

from scutnotice.engine import migrate, tick
from scutnotice.sources import SourceError, fetch_bytes, fetch_jw, fetch_myscut, fetch_youth, fetch_html, feed_rows
from scutnotice.store import Store
from scutnotice.web import create_app


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.settings = {
            "database": base / "cache.sqlite3", "headers_dir": base,
            "admin_user": "mock-user", "admin_password": "mock-password",
            "source_urls": ("https://example.test/index", "https://example.test/feed.xml"),
            "campus_proxy": None, "legacy_tls": False,
        }
        self.store = Store(self.settings["database"])
        self.app = create_app(self.settings, self.store)
        self.client = self.app.test_client()
        auth = base64.b64encode(b"mock-user:mock-password").decode()
        self.admin = {"Authorization": f"Basic {auth}", "X-ScutNotice-Admin": "1"}
        # Suppress actual upstream requests in integration tests.
        for source in self.store.sources():
            self.store.configure(source["id"], "pause")

    def post(self, path, payload, headers=None):
        return self.client.post("/api/admin/sources" + path, json=payload,
                                headers=self.admin if headers is None else headers)

    def source_payload(self, **updates):
        return {"id": "example_one", "label": "新来源", "kind": "rss",
                "url": self.settings["source_urls"][1], "interval": 60} | updates

    def add_legacy(self, ident="example_one", kind="rss", options=None):
        url = self.settings["source_urls"][0 if kind == "html" else 1]
        self.store.add(ident, "存量来源", kind, url, 60, options or {})
        self.store.configure(ident, "pause")
        return url

    @staticmethod
    def item(ident="1234", title="A & B"):
        return {"id": ident, "title": title, "publishedAt": "2026-10-11T00:00:00+08:00",
                "tag": "2", "url": f"https://example.test/view?id={ident}&panel=1"}

    def test_franken_assets_are_local_and_legacy_rss_stays_in_html(self):
        from re import findall
        index = self.client.get("/")
        self.addCleanup(index.close)
        admin = self.client.get("/admin", headers=self.admin)
        vendor = "/assets/vendor/franken-ui/"
        for page in (index, admin):
            self.assertIn((vendor + "core.min.css").encode(), page.data)
            self.assertIn(b'class="uk-theme-zinc"', page.data)
            self.assertNotIn(b"<header class=\"masthead", page.data)
            self.assertIn(b'/assets/appearance.js', page.data)
            self.assertIn('/assets/vendor/lucide/theme-icons.svg#sun'.encode(), page.data)
            self.assertIn('/assets/vendor/lucide/theme-icons.svg#moon'.encode(), page.data)
            self.assertIn('aria-label="深色模式"'.encode(), page.data)
            self.assertIn(b'class="uk-nav uk-nav-default"', page.data)
            self.assertIn(b'<a href="https://nyaku.moe/">Powered by love of izNyaku</a>', page.data)
        self.assertIn("<h1 class=\"display-title\">管理后台</h1>".encode(), admin.data)
        self.assertEqual(len(set(findall(rb'href="(/rss/[^"]+)"', index.data))), 18)
        self.assertIn(b'/rss/myscut_news/myscut_news_0.rss', index.data)
        self.assertIn((vendor + "core.iife.js").encode(), admin.data)
        self.assertNotIn((vendor + "core.iife.js").encode(), index.data)
        self.assertIn("default-src 'self'", admin.headers["Content-Security-Policy"])
        for name, marker in (("core.min.css", b".uk-btn"), ("core.iife.js", b"__FRANKEN_UI_CORE__")):
            with self.client.get(vendor + name) as asset:
                self.assertEqual(asset.status_code, 200)
                self.assertIn(marker, asset.data)

    def test_theme_icon_sprite_is_same_origin(self):
        with self.client.get("/assets/vendor/lucide/theme-icons.svg") as sprite:
            self.assertEqual(sprite.status_code, 200)
            self.assertEqual(sprite.mimetype, "image/svg+xml")
            xml = ElementTree.fromstring(sprite.data)
            self.assertEqual({symbol.attrib["id"] for symbol in xml}, {"sun", "moon"})

    def test_admin_auth_and_bad_inputs(self):
        self.assertEqual(self.client.get("/admin").status_code, 401)
        admin = self.client.get("/admin", headers=self.admin)
        self.assertEqual(admin.status_code, 200)
        self.assertIn("frame-ancestors 'none'", admin.headers["Content-Security-Policy"])
        self.assertEqual(self.post("", self.source_payload(), headers={}).status_code, 401)
        no_header = {"Authorization": self.admin["Authorization"]}
        self.assertEqual(self.post("", self.source_payload(), no_header).status_code, 403)
        self.assertEqual(self.post("", self.source_payload(url="https://other.test/feed")).status_code, 410)
        self.add_legacy()
        self.assertEqual(self.post("/example_one/edit", {"interval": True}).status_code, 400)
        self.assertEqual(self.post("/jw", {"action": []}).status_code, 400)
        self.assertEqual(self.post("/jw", {"action": "archive"}).status_code, 409)
        self.assertEqual(self.post("/jw", {"action": "refresh"}).status_code, 409)
        self.assertEqual(self.client.post("/scut/edit_headers", json={}).status_code, 404)

    def test_unconfigured_admin_has_utf8_page_and_json_api(self):
        for password in (None, ""):
            with self.subTest(password=password):
                no_admin = create_app(self.settings | {"admin_password": password}, self.store)
                client = no_admin.test_client()
                page = client.get("/admin")
                self.assertEqual(page.status_code, 503)
                self.assertEqual(page.content_type, "text/html; charset=utf-8")
                self.assertIn("管理后台未配置", page.get_data(as_text=True))
                self.assertIn("SCUTNOTICE_ADMIN_PASSWORD", page.get_data(as_text=True))
                self.assertEqual(page.headers["Cache-Control"], "no-store")
                self.assertNotIn("WWW-Authenticate", page.headers)
                api = client.get("/api/admin/sources")
                self.assertEqual(api.status_code, 503)
                self.assertEqual(api.get_json(), {"error": "管理员后台未配置"})
                self.assertTrue(api.data.isascii())
                self.assertEqual(client.get("/api/v1/sources").status_code, 200)
                with client.get("/") as home:
                    self.assertEqual(home.status_code, 200)

    def test_rss_preview_links_match_all_legacy_links_without_javascript(self):
        from re import findall
        with self.client.get("/") as home:
            feeds = findall(rb'class="feed-link" href="(/rss/[^"]+)"', home.data)
            previews = findall(rb'href="/preview\?rss=(/rss/[^"]+)"', home.data)
        self.assertEqual(previews, feeds)
        self.assertEqual(len(previews), 18)
        for path in previews:
            with self.subTest(path=path):
                page = self.client.get("/preview", query_string={"rss": path.decode()})
                self.assertEqual(page.status_code, 200)
                self.assertIn(b'href="' + path + b'"', page.data)

    def test_rss_preview_shares_rss_filter_order_and_paging(self):
        other = self.item("other", "非考试通知") | {"tag": "3"}
        fixtures = [self.item(f"preview-{i:02}", f"考试通知 {i:02} A & B") for i in range(27)]
        self.store.import_rows({"jw": [other, *fixtures]}, None)
        path = "/rss/jw/jw_2.rss"
        root = ElementTree.fromstring(self.client.get(path).data)
        xml_titles = [node.text for node in root.findall("channel/item/title")]
        first = self.client.get("/preview", query_string={"rss": path}).get_data(as_text=True)
        second = self.client.get("/preview", query_string={"rss": "http://localhost" + path, "page": 2})
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.count('class="uk-card uk-card-body notice-card"'), 25)
        self.assertIn(xml_titles[0].replace("&", "&amp;"), first)
        self.assertNotIn("非考试通知", first)
        self.assertIn('rel="next"', first)
        self.assertEqual(second.data.count(b'class="uk-card uk-card-body notice-card"'), 2)
        self.assertIn(xml_titles[-1].replace("&", "&amp;"), second.get_data(as_text=True))
        self.assertNotIn(b'rel="next"', second.data)
        self.assertEqual(self.client.get("/preview", query_string={"rss": path, "page": 0}).status_code, 400)
        self.assertEqual(self.client.get("/preview", query_string={"rss": path, "page": 3}).status_code, 404)
        self.assertEqual(self.client.get("/preview", query_string={"rss": path, "page": 21}).status_code, 400)

    def test_rss_preview_rejects_outside_and_unknown_feeds(self):
        for path in ("https://example.test/rss/jw/jw_0.rss", "//example.test/rss/jw/jw_0.rss",
                     "/api/v1/notices", "/rss/jw/jw_0.rss?extra=true", ""):
            with self.subTest(path=path):
                self.assertEqual(self.client.get("/preview", query_string={"rss": path}).status_code, 400)
        self.assertEqual(self.client.get("/preview", query_string={"rss": "/rss/jw/jw_99.rss"}).status_code, 404)

    def test_public_last_fetch_updates_even_when_no_notice_is_added(self):
        path = "/api/v1/sources"
        self.assertIsNone(self.client.get(path).get_json()["lastFetchAt"])
        self.store.configure("jw", "enable")
        self.store.claim("running")
        self.assertIsNone(self.client.get(path).get_json()["lastFetchAt"])
        timestamp = "2026-12-11T04:20:00+00:00"
        with patch("scutnotice.store.iso_now", return_value=timestamp):
            self.store.finish("jw", "running", [])
        self.assertEqual(self.client.get(path).get_json()["lastFetchAt"], timestamp)
        self.assertIsNone(self.client.get("/lastUpdated").get_json()["lastUpdated"])
        self.store.configure("jw", "refresh")
        self.store.claim("failed")
        later = "2026-12-11T05:20:00+00:00"
        with patch("scutnotice.store.iso_now", return_value=later):
            self.store.finish("jw", "failed", error="上游响应超时")
        self.assertEqual(self.client.get(path).get_json()["lastFetchAt"], later)
        self.assertIsNone(self.client.get("/lastUpdated").get_json()["lastUpdated"])

    def test_fetch_queue_tracks_the_scheduler_and_excludes_disabled_sources(self):
        path = "/api/admin/sources"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.admin).get_json()["fetchQueue"],
                         {"running": [], "waiting": [], "scheduled": []})
        self.store.configure("jw", "enable")
        self.store.configure("xy", "enable")
        def queue():
            return self.client.get(path, headers=self.admin).get_json()["fetchQueue"]
        self.assertEqual([job["id"] for job in queue()["waiting"]], ["jw", "xy"])
        self.assertEqual(self.store.claim("run")["id"], "jw")
        current = queue()
        self.assertEqual([job["id"] for job in current["running"]], ["jw"])
        self.assertIsNotNone(current["running"][0]["startedAt"])
        self.assertEqual([job["id"] for job in current["waiting"]], ["xy"])
        self.assertEqual(self.post("/jw", {"action": "refresh"}).get_json()["status"], "in_progress")
        self.store.finish("jw", "run", [])
        current = queue()
        self.assertEqual([job["id"] for job in current["scheduled"]], ["jw"])
        self.assertGreater(current["scheduled"][0]["dueAt"], 0)
        self.post("/jw", {"action": "refresh"})
        self.assertEqual([job["id"] for job in queue()["waiting"]], ["jw", "xy"])
        self.store.configure("jw", "pause")
        self.assertEqual([job["id"] for job in queue()["waiting"]], ["xy"])

    def test_last_fetch_result_records_only_completed_runs(self):
        def result():
            rows = self.client.get("/api/admin/sources", headers=self.admin).get_json()["items"]
            return next(row["lastFetch"] for row in rows if row["id"] == "jw")
        self.store.configure("jw", "enable")
        self.assertIsNone(result())
        fixture = [self.item(f"sample-{i}", f"通知 {i}") for i in range(12)]
        tick(self.store, self.settings, lambda *_: fixture)
        first = result()
        self.assertEqual((first["count"], first["newCount"], len(first["sample"])), (12, 12, 10))
        self.assertEqual(first["sample"][0]["title"], "通知 0")
        self.assertIsNotNone(first["completedAt"])
        self.store.configure("jw", "refresh")
        self.store.claim("next-run")
        self.assertEqual(result(), first)
        self.store.finish("jw", "next-run", fixture)
        self.assertEqual(result()["newCount"], 0)
        self.assertEqual(result()["count"], 12)

        self.store.configure("jw", "refresh")
        self.store.claim("failing")
        self.store.finish("jw", "failing", error="上游响应超时")
        failed = result()
        self.assertEqual(failed["error"], "上游响应超时")
        self.assertIsNone(failed["count"])
        self.assertEqual(failed["sample"], [])
        self.assertEqual(len(self.store.notices("jw")), 12)
        self.assertIn("通知 0".encode(), self.client.get("/rss/jw/jw_0.rss").data)
        self.store.configure("jw", "refresh")
        self.store.claim("empty-success")
        self.store.finish("jw", "empty-success")
        self.assertEqual((result()["count"], result()["newCount"]), (0, 0))
        self.assertIsNone(result()["error"])

    def test_last_fetch_falls_back_to_known_legacy_fields(self):
        with self.store.db() as db:
            db.execute("UPDATE sources SET last_success=?,last_count=3 WHERE id='jw'",
                       ("2026-12-10T08:00:00+00:00",))
            db.execute("UPDATE sources SET last_error='超时' WHERE id='xy'")
        rows = {row["id"]: row["lastFetch"] for row in self.store.admin_overview()}
        self.assertEqual(rows["jw"], {"completedAt": "2026-12-10T08:00:00+00:00",
                                       "count": 3, "newCount": None, "error": None, "sample": []})
        self.assertEqual(rows["xy"]["error"], "超时")
        self.assertIsNone(rows["xy"]["completedAt"])

    def test_preview_is_authenticated_bounded_and_read_only(self):
        self.post("/jw", {"action": "enable"})
        tick(self.store, self.settings, lambda *_: [self.item()])
        self.add_legacy()
        self.add_legacy("example_html", "html", {"row": "li", "link": "a", "title": "a"})
        previous = self.store.sources(include_archived=True)
        notices = self.store.notices()
        called = []

        def fetch(source, settings):
            called.append((source, settings))
            return [self.item(str(i), "A" * 320 if i == 0 else "试抓通知") for i in range(11)]

        browser = create_app(self.settings, self.store, preview_fetch=fetch).test_client()
        path = "/api/admin/preview"
        sample = {"pluginId": "example_one"}
        self.assertEqual(browser.post(path, json=sample).status_code, 401)
        self.assertEqual(browser.post(path, json=sample,
            headers={"Authorization": self.admin["Authorization"]}).status_code, 403)
        for body in (sample | {"pluginId": "myscut_gw"}, sample | {"url": "https://unexpected.test/a"},
                     {"pluginId": "example_html", "options": {"row": "[", "link": "a", "title": "a"}}):
            self.assertEqual(browser.post(path, json=body, headers=self.admin).status_code, 400)
        self.assertFalse(called)
        reply = browser.post(path, json=sample, headers=self.admin)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.headers["Cache-Control"], "no-store")
        self.assertEqual(reply.json["count"], 11)
        self.assertEqual(len(reply.json["items"]), 5)
        self.assertEqual(len(reply.json["items"][0]["title"]), 300)
        html = {"pluginId": "example_html", "options": {"row": "li", "link": "a[href]", "title": "a"}}
        self.assertEqual(browser.post(path, json=html, headers=self.admin).status_code, 200)
        self.assertEqual(called[1][0]["options"]["row"], "li")
        self.assertTrue(called[1][1]["preview"])
        self.assertIsNone(called[1][1]["campus_proxy"])
        self.assertFalse(called[1][1]["legacy_tls"])
        self.assertEqual(self.store.sources(include_archived=True), previous)
        self.assertEqual(self.store.notices(), notices)

    def test_preview_errors_and_empty_results(self):
        self.add_legacy()
        self.add_legacy("example_html", "html", {"row": "li", "link": "a", "title": "a"})
        def fetch(source, settings):
            if source["url"].endswith("index"):
                raise SourceError("未找到通知列表")
            return []
        browser = create_app(self.settings, self.store, preview_fetch=fetch).test_client()
        failed = browser.post("/api/admin/preview", headers=self.admin,
                              json={"pluginId": "example_html", "options": {"row": "li", "link": "a", "title": "a"}})
        self.assertEqual(failed.status_code, 422)
        self.assertEqual(failed.json["error"], "未找到通知列表")
        empty = browser.post("/api/admin/preview", headers=self.admin,
                             json={"pluginId": "example_one"})
        self.assertEqual(empty.json, {"count": 0, "items": []})

    def test_legacy_collect_archive_and_restore_without_restart(self):
        self.add_legacy()
        self.assertEqual(self.post("/example_one", {"action": "enable"}).status_code, 200)
        self.assertTrue(tick(self.store, self.settings, lambda source, _: [self.item()]))
        self.assertFalse(tick(self.store, self.settings, lambda *_: self.fail("not due")))
        rss_path = "/rss/example_one/example_one_0.rss"
        first = self.client.get(rss_path)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.mimetype, "application/rss+xml")
        self.assertEqual(ElementTree.fromstring(first.data).findtext("channel/item/title"), "A & B")
        self.assertEqual(self.client.get(rss_path, headers={"If-None-Match": first.headers["ETag"]}).status_code, 304)
        self.assertEqual(self.post("/example_one", {"action": "archive"}).status_code, 200)
        sources = self.client.get("/api/v1/sources").json["items"]
        self.assertNotIn("example_one", {row["id"] for row in sources})
        self.assertEqual(self.client.get(rss_path).data, first.data)
        self.assertEqual(self.post("/example_one", {"action": "restore"}).status_code, 200)
        self.assertEqual(self.post("/example_one", {"action": "interval", "interval": 20}).status_code, 200)
        self.assertEqual(self.store.source("example_one")["interval_minutes"], 20)

    def test_legacy_site_config(self):
        cfg = {"row": "li", "title": "a", "link": "a[href]", "date": "time"}
        self.add_legacy(kind="html", options=cfg)
        bad = self.post("/example_one/edit", {"options": cfg | {"row": "["}})
        self.assertEqual(bad.status_code, 400)
        edited = self.post("/example_one/edit", {"options": cfg | {"row": ".new li"}, "interval": 20})
        self.assertEqual(edited.status_code, 200)
        saved = self.store.source("example_one")
        self.assertEqual(saved["interval_minutes"], 20)
        self.assertEqual(json.loads(saved["options"])["row"], ".new li")
        self.assertEqual(self.post("/jw/edit", self.source_payload()).status_code, 400)
        public = self.client.get("/api/v1/sources")
        self.assertEqual(public.status_code, 200)
        self.assertNotIn(self.settings["source_urls"][1], public.get_data(as_text=True))
        self.assertNotIn("mock", self.client.get("/api/admin/sources", headers=self.admin).get_data(as_text=True))

    def test_no_change_failure_and_racing_state_preserve_feed(self):
        self.post("/jw", {"action": "enable"})
        tick(self.store, self.settings, lambda *_: [self.item()])
        before = self.store.source("jw")
        feed = self.client.get("/rss/jw/jw_0.rss").data
        self.assertTrue(before["last_new"])
        self.post("/jw", {"action": "refresh"})
        tick(self.store, self.settings, lambda *_: [self.item()])
        self.assertEqual(self.store.source("jw")["last_new"], before["last_new"])

        def fail(*args):
            raise SourceError("解析失败")

        self.post("/jw", {"action": "refresh"})
        last_success = self.store.source("jw")["last_success"]
        tick(self.store, self.settings, fail)
        after = self.store.source("jw")
        self.assertEqual(after["last_success"], last_success)
        self.assertEqual(after["last_error"], "解析失败")
        self.assertEqual(self.client.get("/rss/jw/jw_0.rss").data, feed)

        self.post("/jw", {"action": "refresh"})
        parallel = Store(self.settings["database"])
        self.assertEqual(self.store.claim("one")["id"], "jw")
        self.assertIsNone(parallel.claim("two"))
        self.assertEqual(self.post("/jw", {"action": "refresh"}).json["status"], "in_progress")
        self.post("/jw", {"action": "pause"})
        self.store.finish("jw", "one", [self.item("discarded")])
        self.assertEqual(self.client.get("/rss/jw/jw_0.rss").data, feed)

    def test_migrate_idempotent_with_old_rss_guid_and_api(self):
        base = Path(self.tmp.name)
        record = {"id": "123", "title": "期末 & 选课", "createTime": "2026.10.11", "tag": 2,
                  "INTERNAL_DATA": "raw not public"}
        (base / "jw_q.json").write_text(json.dumps({"123": record, "124": record | {"id": "124", "tag": 6}}))
        (base / "jw_long.json").write_text(json.dumps({"123": record | {"tag": "2"}}))
        (base / "lastUpdated.txt").write_text("2026-10-11T02:00:00+00:00")
        self.assertEqual(migrate(self.store, base), 2)
        self.assertEqual(migrate(self.store, base), 0)
        reply = self.client.get("/rss/jw/jw_2.rss")
        entries = ElementTree.fromstring(reply.data).findall("channel/item")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].findtext("guid"),
                         "https://jw.scut.edu.cn/zhinan/cms/article/view.do?type=posts&id=123")
        self.assertEqual(entries[0].findtext("pubDate"), "Sun, 11 Oct 2026 00:00:00 +0800")
        self.assertEqual(self.client.get("/lastUpdated").json["lastUpdated"], "2026-10-11T02:00:00+00:00")
        public = self.client.get("/api/v1/notices?source=jw&limit=1")
        self.assertNotIn("INTERNAL_DATA", public.get_data(as_text=True))
        self.assertEqual(public.json["items"][0]["id"], "124")
        self.assertEqual(public.json["nextOffset"], 1)
        self.assertEqual(self.client.get("/api/v1/notices?source=jw&limit=1&offset=1").json["nextOffset"], None)
        self.assertEqual(self.client.get("/api/v1/notices?limit=101").status_code, 400)
        self.assertEqual(self.client.get("/api/v1/notices?source=gone").status_code, 404)
        self.assertEqual(self.client.get("/rss/jw/xy_0.rss").status_code, 404)
        self.assertEqual(self.client.get("/rss/xy/xy_3.rss").status_code, 404)

    def test_migration_atomic_on_bad_file(self):
        base = Path(self.tmp.name)
        (base / "jw_long.json").write_text('{"123":{"title":"test","tag":2}}')
        (base / "youth_long.json").write_text("broken")
        with self.assertRaises(ValueError):
            migrate(self.store, base)
        self.assertFalse(self.store.notices())

    def test_home_preserves_news_url_and_legacy_tags(self):
        home = self.client.get("/")
        with home:
            self.assertIn("/rss/myscut_news/myscut_news_0.rss", home.get_data(as_text=True))
        for src in self.client.get("/api/v1/sources").json["items"]:
            for feed in src["feeds"]:
                self.assertEqual(self.client.get(feed["url"]).status_code, 200)


class AdapterTests(unittest.TestCase):
    def test_preview_transport_reuses_exact_allowlist_no_credentials_or_redirect(self):
        url = "https://fixture.test/notices"
        settings = {"source_urls": (url,), "preview": True, "campus_proxy": "unused"}
        with patch("scutnotice.sources.requests.Session") as session:
            with self.assertRaises(SourceError):
                fetch_bytes({"kind": "rss"}, settings, "GET", url + "?other")
            session.assert_not_called()
            request = session.return_value.__enter__.return_value.request
            response = request.return_value.__enter__.return_value
            response.status_code = 302
            with self.assertRaisesRegex(SourceError, "302"):
                fetch_bytes({"kind": "html"}, settings, "GET", url)
            self.assertFalse(request.call_args.kwargs["allow_redirects"])
            self.assertEqual(request.call_args.kwargs["proxies"], {})
            self.assertEqual(request.call_args.kwargs["headers"], {"User-Agent": "ScutNotice/2.0"})
            response.status_code = 200
            response.iter_content.return_value = [b"a" * (1024 * 1024 + 1)]
            with self.assertRaisesRegex(SourceError, "响应过大"):
                fetch_bytes({"kind": "rss"}, settings, "GET", url)

    def test_builtin_jw(self):
        def fetch(method, url, **kwargs):
            self.assertEqual(method, "POST")
            self.assertEqual(kwargs["params"]["category"], 1)
            return b'{"list":[{"id":123,"title":"<b>Title</b>","createTime":"2026.11.03","tag":1}]}'
        result = fetch_jw({"id": "xy", "kind": "jw"}, fetch)[0]
        self.assertEqual(result["title"], "Title")
        self.assertEqual(result["tag"], "1")
        self.assertEqual(result["id"], "123")

    def test_myscut_session_failure_and_normalization(self):
        src = {"id": "myscut_news", "kind": "myscut", "url": "https://my.scut.edu.cn"}
        with self.assertRaises(SourceError):
            fetch_myscut(src, lambda *args, **kwargs: b'{"status":"logged_out"}')

        def fetch(method, url, **kwargs):
            self.assertEqual(kwargs["json"]["TYPE_NAME"], "校园新闻")
            return b'{"list":[{"RESOURCE_ID":9,"PIM_TITLE":"title","CREATE_TIME":0,"TYPE_NAME":"news"}]}'
        result = fetch_myscut(src, fetch)[0]
        self.assertEqual(result["publishedAt"], "1970-01-01T08:00:00+08:00")
        self.assertTrue(result["url"].endswith("#act=up/pim/showpim&id=9"))

    def test_youth_link_and_invalid_list(self):
        src = {"url": "https://www2.scut.edu.cn/youth/tzgg/list.htm"}
        with self.assertRaises(SourceError):
            fetch_youth(src, lambda *_: b"<body>Login</body>")
        result = fetch_youth(src, lambda *_: b'<ul class="main-list"><li>'
                      b'<a href="/youth/c100/page.htm"><div class="title"><span>News</span></div></a>'
                      b'<div class="date">2026-04-20</div></li></ul>')[0]
        self.assertEqual(result["url"], "https://www2.scut.edu.cn/youth/c100/page.htm")

    def test_rss_atom_and_disallowed_link(self):
        base = "https://example.test/feed"
        data = b'<rss><channel><item><title>One</title><link>/note</link></item></channel></rss>'
        self.assertEqual(feed_rows(data, base)[0]["url"], "https://example.test/note")
        atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>A</id><title>B</title><link href="/c"/></entry></feed>'
        self.assertEqual(feed_rows(atom, base)[0]["id"], "A")
        with self.assertRaises(SourceError):
            feed_rows(data.replace(b"/note", b"javascript:alert(1)"), base)

    def test_html_selectors(self):
        cfg = {"row": ".notes li", "link": "a", "title": "a", "date": "time"}
        src = {"url": "https://example.test/ann/index", "options": cfg}
        html = b'<ul class="notes"><li><a href="note">Test</a><time datetime="2026-04-20">Today</time></li></ul>'
        result = fetch_html(src, lambda *_: html)[0]
        self.assertEqual(result["url"], "https://example.test/ann/note")
        self.assertEqual(result["publishedAt"], "2026-04-20T00:00:00+08:00")
        with self.assertRaises(SourceError):
            fetch_html(src, lambda *_: b"<div>new markup</div>")


if __name__ == "__main__":
    unittest.main()
