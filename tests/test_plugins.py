import base64
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scutnotice.engine import tick
from scutnotice.source_plugins import FetchClient, Registry
from scutnotice.sources import SourceError
from scutnotice.store import SCHEMA, Store
from scutnotice.web import create_app

SOURCE = "fixture-library"
URL = "https://library.example.test/notices"
FIELDS = [{"key": "limit", "label": "条数", "type": "number", "required": True, "min": 1, "max": 25, "default": 10}]
CODE = """from scutnotice.plugin_sdk import notice
def fetch(source, client):
    return [notice("one", "图书馆公告", source["url"] + "/one", "2026-12-03", tag="1")]
"""


class RuntimePluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.directory = base / "plugins"
        self.directory.mkdir()
        self.settings = {"database": base / "source.sqlite3", "headers_dir": base,
                         "admin_user": "admin", "admin_password": "test",
                         "source_urls": (URL,), "plugin_dir": self.directory,
                         "campus_proxy": None, "legacy_tls": False}
        self.store = Store(self.settings["database"])
        self.registry = Registry(self.settings)
        self.app = create_app(self.settings, self.store, registry=self.registry)
        self.client = self.app.test_client()
        self.headers = {"Authorization": "Basic " + base64.b64encode(b"admin:test").decode(),
                        "X-ScutNotice-Admin": "1"}
        for row in self.store.sources():
            self.store.configure(row["id"], "pause")

    def install(self, ident=SOURCE, code=CODE, **kwargs):
        folder = self.directory / ident
        folder.mkdir(exist_ok=True)
        metadata = {"id": ident, "name": "图书馆通知", "description": "测试网站",
                    "url": URL, "fetchUrls": [URL], "feeds": {"1": "开放公告"},
                    "version": "1.0.0", "apiVersion": 1, "fields": FIELDS}
        (folder / "manifest.json").write_text(json.dumps(metadata | kwargs), encoding="utf-8")
        (folder / "plugin.py").write_text(code, encoding="utf-8")
        return folder

    def state(self):
        reply = self.client.get("/api/admin/sources", headers=self.headers)
        self.assertEqual(reply.status_code, 200)
        return reply.json

    def items(self):
        return {row["id"]:row for row in self.state()["items"]}

    def post(self, suffix, payload, headers=None):
        return self.client.post("/api/admin/" + suffix, json=payload,
                                headers=self.headers if headers is None else headers)

    def configure(self, options=None, **kwargs):
        return self.post(f"sources/{SOURCE}/edit", {"options": options or {}, "interval": 45} | kwargs)

    def test_discover_preview_schedule_unload_upgrade_and_reconfigure(self):
        self.assertNotIn(SOURCE, self.items())
        path = self.install()
        row = self.items()[SOURCE]
        self.assertEqual(row["pluginId"], SOURCE)
        self.assertEqual(row["pluginStatus"], "unconfigured")
        self.assertFalse(row["configured"])
        self.assertEqual(self.client.get(f"/rss/{SOURCE}/{SOURCE}_0.rss").status_code, 404)
        preview = self.post("preview", {"pluginId": SOURCE})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.json["items"][0]["title"], "图书馆公告")
        self.assertIsNone(self.store.source(SOURCE))
        self.assertEqual(self.configure({"limit": 10**500}).status_code, 400)
        self.assertEqual(self.configure(url=URL + "/different").status_code, 400)
        self.assertEqual(self.configure().status_code, 201)
        self.assertFalse(self.store.source(SOURCE)["enabled"])
        self.assertFalse(tick(self.store, self.settings, registry=self.registry))
        self.assertEqual(self.post(f"sources/{SOURCE}", {"action": "enable"}).status_code, 200)
        self.assertTrue(tick(self.store, self.settings, registry=self.registry))
        href = f"/rss/{SOURCE}/{SOURCE}_1.rss"
        original = self.client.get(href)
        self.assertEqual(original.status_code, 200)
        self.assertIn(b"/notices/one", original.data)
        self.assertEqual(self.client.get(f"/api/v1/notices?source={SOURCE}&tag=1").json["items"][0]["id"], "one")
        self.assertEqual(self.store.source(SOURCE)["plugin_config_version"], 1)
        # Atomic removal from the watched catalogue, without a server restart.
        path.rename(self.directory / ".retired")
        self.assertEqual(self.items()[SOURCE]["pluginStatus"], "missing")
        self.assertEqual(self.post(f"sources/{SOURCE}", {"action":"refresh"}).status_code, 409)
        self.assertFalse(tick(self.store, self.settings, registry=self.registry))
        self.assertEqual(self.client.get(href).data, original.data)
        self.install(code=CODE.replace('"one"', '"two"'), version="1.1.0", configVersion=2,
                     fields=[{"key":"section", "label":"分类", "type":"text", "required":True}])
        self.assertEqual(self.items()[SOURCE]["pluginStatus"], "invalid_config")
        self.assertFalse(tick(self.store, self.settings, registry=self.registry))
        self.assertEqual(self.configure().status_code, 400)
        self.assertEqual(self.configure({"section":"公开资讯"}).status_code, 200)
        self.assertEqual(self.items()[SOURCE]["pluginStatus"], "ready")
        self.assertTrue(tick(self.store, self.settings, registry=self.registry))
        self.assertEqual({item["id"] for item in self.store.notices(SOURCE)}, {"one","two"})

    def test_hot_replacement_fences_inflight_result(self):
        self.install()
        self.configure()
        self.post(f"sources/{SOURCE}", {"action": "enable"})

        def stale(source, settings):
            self.install(code=CODE.replace('"one"', '"fresh"'), version="1.0.1")
            return [{"id":"discard", "title":"old result", "url":URL, "publishedAt":None, "tag":"0"}]

        self.assertTrue(tick(self.store, self.settings, fetch=stale, registry=self.registry))
        self.assertEqual(self.store.notices(SOURCE), [])
        self.assertIsNone(self.store.source(SOURCE)["run_token"])
        self.assertTrue(tick(self.store, self.settings, registry=self.registry))
        self.assertEqual(self.store.notices(SOURCE)[0]["id"], "fresh")

    def test_no_web_installer_or_arbitrary_binding_and_safe_config_load(self):
        self.install()
        self.assertEqual(self.post("sources", {"id":"unvetted","url":URL}).status_code, 410)
        self.assertEqual(self.post("plugins/install", {"url":URL}).status_code, 404)
        self.assertEqual(self.post("sources/unknown-site/edit", {"options":{}}).status_code, 400)
        self.assertEqual(self.post("preview", {"pluginId": SOURCE}, headers={}).status_code, 401)
        self.assertEqual(self.post("preview", {"pluginId": SOURCE, "url":"https://unknown.test/" }).status_code, 400)
        self.assertEqual(self.post(f"sources/{SOURCE}/edit", {"pluginId":"other", "options":{}}).status_code, 400)
        package = self.install(ident="api-mismatch", apiVersion=2, code='raise Exception("marker - private")')
        self.assertIn("不兼容", self.items()["api-mismatch"]["pluginError"])
        package.rename(self.directory / ".api-mismatch")
        self.install(ident="broken-demo", code='raise Exception("marker - private")')
        self.assertNotIn("marker", self.items()["broken-demo"]["pluginError"])
        self.install(ident="jw", code='raise Exception("cannot replace builtin")')
        self.assertEqual(self.items()["jw"]["pluginStatus"], "ready")
        (self.directory / "alias-site").symlink_to(self.directory / SOURCE, target_is_directory=True)
        self.assertNotIn("alias-site", self.items())
        (self.directory / SOURCE / "plugin.py").chmod(0o666)
        self.assertEqual(self.items()[SOURCE]["pluginStatus"], "unavailable")

    def test_legacy_source_id_remains_reserved_even_when_archived(self):
        self.store.add(SOURCE, "旧存量 RSS", "rss", URL, 60, {})
        self.store.configure(SOURCE, "archive")
        self.install(code='raise Exception("legacy ID cannot be taken over")')
        rows = self.items()
        self.assertTrue(rows[SOURCE]["archived"])
        self.assertEqual(rows[SOURCE]["kind"], "rss")
        self.assertEqual(rows[SOURCE]["pluginStatus"], "ready")
        self.assertEqual(self.client.get(f"/rss/{SOURCE}/{SOURCE}_0.rss").status_code, 200)
        inventory = self.state()
        self.assertIn("旧存量 RSS", inventory["plugins"][-1]["name"])
        self.assertEqual(inventory["pluginIssues"][0]["id"], SOURCE)

    def test_reference_package_defaults_to_offline_demo(self):
        source_path = Path(__file__).resolve().parents[1] / "examples/source_plugins/demo-library"
        shutil.copytree(source_path, self.directory / "demo-library")
        self.assertEqual(self.items()["demo-library"]["pluginStatus"], "unconfigured")
        with patch("scutnotice.source_plugins.fetch_bytes") as transport:
            reply = self.post("preview", {"pluginId":"demo-library"})
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.json["count"], 2)
            transport.assert_not_called()
        self.assertIsNone(self.store.source("demo-library"))

    def test_broker_enforces_exact_package_urls_and_preview_request_limit(self):
        self.install(fetchUrls=[URL, URL + "/latest"])
        plugin = self.registry.snapshot()[SOURCE]
        with patch("scutnotice.source_plugins.fetch_bytes", side_effect=SourceError("not approved")) as send:
            broker = FetchClient(plugin, self.settings, preview=True)
            with self.assertRaises(SourceError):
                broker.get(URL + "/unlisted")
            self.assertEqual(send.call_args.args[1]["source_urls"], (URL, URL + "/latest"))
            self.assertTrue(send.call_args.args[1]["preview"])
            with self.assertRaises(SourceError):
                broker.get(URL)
            with self.assertRaisesRegex(SourceError, "超出次数"):
                broker.get(URL)
            self.assertEqual(send.call_count, 2)

    def test_schema_upgrade_keeps_legacy_history(self):
        previous = self.directory.parent / "old.sqlite3"
        before = SCHEMA.replace(" plugin_config_version INTEGER NOT NULL DEFAULT 1, feed_tags TEXT NOT NULL DEFAULT '{}',\n", "")
        with sqlite3.connect(previous) as conn:
            conn.executescript(before)
            conn.execute("""INSERT INTO sources(id,label,kind,url,interval_minutes)
                          VALUES ('old-feed','老订阅','rss',?,60)""", (URL,))
            conn.execute("""INSERT INTO notices(source_id,id,title,tag,url)
                          VALUES ('old-feed','stable','历史公告','0',?)""", (URL,))
        migrated = Store(previous)
        migrated.initialize()
        self.assertEqual(migrated.source("old-feed")["plugin_config_version"], 1)
        self.assertEqual(migrated.notices("old-feed")[0]["id"], "stable")
        result = create_app(self.settings, migrated).test_client().get("/rss/old-feed/old-feed_0.rss")
        self.assertEqual(result.status_code, 200)
        self.assertIn(URL.encode(), result.data)
