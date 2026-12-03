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

后台可以添加部署者已批准的 RSS、Atom 或普通网页列表，以同一套 UI 编辑、启用、暂停、归档、恢复和手动触发。普通网页配置 CSS 选择器，不执行脚本。暂停保留已有订阅；归档还会从来源目录隐藏，旧 RSS URL 继续可用。内置来源默认每 60 分钟检查一次；校内统一门户首次部署时先暂停。RSS 和 API 会公开所导入、抓取的标题与链接，请仅迁移和启用允许公开发布的通知来源。

详见 [部署、迁移、来源和 API 文档](doc.md)。

## 自检

```bash
python -m unittest discover -s tests -v
```
