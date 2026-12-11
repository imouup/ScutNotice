# 审问Notice（ScutNotice）

华南理工大学通知的 RSS 聚合服务。一个 Python 进程就能运行原有订阅页、管理后台、定时抓取和只读 API，不再依赖 n8n、另一个 RSS 服务或额外数据库进程。

## 启动

需要 Python **3.10+**。在仓库根目录：

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export SCUTNOTICE_ADMIN_PASSWORD='用密码管理器生成的高强度密码'
python -m scutnotice serve
```

- 首页：`http://127.0.0.1:8080/`
- 后台：`http://127.0.0.1:8080/admin`，默认用户名 `admin`。未设置密码时后台关闭。
- RSS：原有 `/rss/<source>/<source>_<tag>.rss` 路径不变，如校园新闻 `/rss/myscut_news/myscut_news_0.rss`。公网升级继续使用原域名。
- JSON API：`GET /api/v1/sources`、`GET /api/v1/notices?source=jw&tag=2&limit=25&offset=0`。
- 旧的 `GET /lastUpdated` 保留；返回最新入库通知的时间，不表示服务最近一次成功联网。

每个网站或独立订阅栏目是一个来源插件。审查后把插件装到部署者控制的目录，后台无需重启即可发现、配置、试抓、启用或暂停；试抓不写入数据，也不启动调度。原有 RSS 历史不因卸载插件而丢失。[如何开发网站来源插件](PLUGINS.md)。统一门户首次部署时先暂停；RSS 和 API 会公开所导入、抓取的标题与链接，请仅迁移和启用允许公开发布的通知来源。

详见 [部署、迁移、来源和 API 文档](doc.md)。

两页共用本地 [Franken UI 2.1.2](public/assets/vendor/franken-ui/README.md) 主题；不需要前端构建步骤或在线 CDN。深色模式默认跟随系统，手动切换在订阅页和后台之间共享。原有 RSS 地址在 JavaScript 关闭时仍可直接访问。

## 自检

```bash
python -m unittest discover -s tests -v
```
