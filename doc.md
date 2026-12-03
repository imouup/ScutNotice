# ScutNotice 部署与接口

## 替换现有部署

1. 备份旧 `data/`、RSS 快照、反向代理配置和自行维护的上游登录配置。不要将密码、Cookie、代理凭据或持久化数据库放进 Git。
2. 安装依赖后，先设置目标 `SCUTNOTICE_DB`（可选），在空闲时段执行 `python -m scutnotice migrate /路径/到旧/data`。只迁移允许由此站点发布的数据，因为导入后的标题与文章链接将通过 RSS 和 API 公开。迁移读取 `*_long.json`、`*_q.json` 和 `lastUpdated.txt`；同一来源按 ID 去重，历史长存储优先。可以重跑，不会覆盖已导入记录。任一文件结构不合法时整批不写入。迁移不会读取旧会话文件，也不会联网。若只有 RSS 文件，保留旧目录备查；当前迁移不把旧 XML 当作数据库导入源。
3. 在内部端口启动 `python -m scutnotice serve --port 8080`，以和生产相同的反向代理配置检查首页、后台以及旧 URL，例如 `/rss/jw/jw_0.rss`、`/rss/jw/jw_2.rss` 和 `/rss/myscut_news/myscut_news_0.rss`。检查相同条目的 URL / GUID 和订阅有效性。RSS 最近 500 条以原文章 URL 为 GUID；数据库不因此删历史，可用 API 分页访问。
4. 经验证后，将原有域名的 HTTP(S) 请求转发至新服务，替换旧的静态 RSS 直出和 `/lastUpdated` 转发。停用旧 n8n 计划和旧的两个 Flask 服务。无需要求订阅者换地址。建议保留旧服务和文件备份直到确认迁移无误；回退可将反代切回先前的上游。

服务默认只监听回环地址。远程后台务必放在 **HTTPS** 反向代理后，建议再限制管理 IP 或用额外的身份认证和速率限制。API 不配跨域授权或管理端共享缓存；管理写请求需要 Basic 身份认证、JSON 和 `X-ScutNotice-Admin: 1`。后台的「试抓」仅访问同一部署白名单中的公开 RSS / Atom 或 HTML 地址，不携带校园凭据，不修改配置、已入库通知或调度，最多展示 5 条。试抓使用较短超时与 1 MiB 响应上限，每个进程同一时间只执行一次。如需单独部署工作进程，可用 `serve --no-worker` 加 `python -m scutnotice worker`，两者使用同一个本机 SQLite 文件和配置。Worker 大约每五秒从库中领取任务，不需要重启才能启停来源。

| 环境变量 | 用途 |
| --- | --- |
| `SCUTNOTICE_DB` | SQLite 路径，默认 `data/scutnotice.sqlite3`。请使用持久本地卷，备份用 SQLite backup 而非拷贝运行中的 DB 单文件。 |
| `SCUTNOTICE_ADMIN_USER` | 登录用户名，默认 `admin`。 |
| `SCUTNOTICE_ADMIN_PASSWORD` | 管理密码，未设置则禁用管理页面与 API。请从部署凭据存储注入。 |
| `SCUTNOTICE_CAMPUS_PROXY` | 可选的可信校园访问代理，比如 `socks5h://proxy.example:1080`。仅用于自带的 SCUT 适配器，不用于新增来源。 |
| `SCUTNOTICE_HEADERS_DIR` | 默认 `data/headers`。自行放置私有 JSON 请求头（`jw_headers.json`、`myscut_headers.json`、`youth_headers.json`）；文件可在进程运行时更新，建议以原子重命名替换并限制文件权限。系统不会通过后台返回这些值。 |
| `SCUTNOTICE_MYSCUT_LEGACY_TLS` | 只有确认校园门户需要兼容旧 TLS 时才设为 `1`；只作用于 MySCUT，仍验证证书。 |
| `SCUTNOTICE_SOURCE_URLS` | 空格分隔的精确公共 HTTPS 地址白名单，只加入已核验且允许聚合发布的来源。新增白名单地址需重启读取部署配置；白名单内的来源可在后台即时热插拔。不要列入内网、重定向地址或带有授权令牌的 URL。 |

抓取失败不会覆盖旧 RSS 或成功时间。管理页分别展示最近尝试、最近成功与最近新增。统一门户首次部署时默认暂停；配置授权的访问方式后，再在后台启用确有权转发的栏目。这样不会在新部署时默认使用学校登录状态抓取内容。切勿把仅限登录的内容发布到无身份验证的站点。受限部署可在反代上对整个站点加访问控制。

## 来源适配器

- **教务处**：`jw` 和 `xy`。教务处分类：0 全部、1 选课、2 考试、3 实践、4 交流、5 教师、6 信息；学院分类：0、1、2、6。
- **统一门户**：`myscut_gw` 公务、`myscut_sw` 事务、`myscut_xz` 行政、`myscut_dw` 党务、`myscut_xs` 学术、`myscut_news` 新闻。分类为 0。
- **校团委**：`youth`，分类为 0。
- **RSS / Atom**：支持 RSS 2.0 及 Atom，用上游 ID 或链接去重，归并到分类 0。
- **网页列表**：配置通知条目及条目中的链接、标题、可选日期 CSS 选择器；例如 `.notices li`、`a[href]`、`a`、`time`。日期可使用标签内 `datetime` 属性。适用于 HTML 返回的内容，不运行页面 JavaScript。新适配器可以在 `scutnotice/sources.py` 注册；后台不会从网络下载或执行插件代码。

服务访问上游时不跟随重定向；自定义来源只能抓部署者批准的精确 URL，不携带校园凭据。每次最多读 4 MiB，并设置连接及读取超时。内置 JSON 端点查询首 50 条；迁移保留当前的历史通知，首次部署不主动遍历所有历史页。

## 公开 JSON API

`GET /api/v1/sources` 返回 `items`，每项包含 `id`、`name`、`refreshEnabled`、`intervalMinutes`、`lastSuccessfulFetchAt`、`lastNewNoticeAt` 以及 `feeds`（`tag`、`name`、`url`）。不可从 API 读取 Cookie、调度凭据或原始校内数据。

`GET /api/v1/notices` 参数：

| 参数 | 默认 | 含义 |
| --- | --- | --- |
| `source` | 全部 | 来源 ID，如 `jw` |
| `tag` | 不筛选 | 需要同时指定来源（0 表示全部） |
| `limit` | 25 | 1–100 |
| `offset` | 0 | 0–100000 |

响应示例：

```json
{
  "items": [
    {"source":"jw","id":"123","title":"考试安排","publishedAt":"2026-10-11T00:00:00+08:00","tag":"2","url":"https://jw.scut.edu.cn/example"}
  ],
  "limit":25,
  "offset":0,
  "nextOffset":null
}
```

记录按通知时间倒序（无日期最后），相同时间按来源与 ID 固定排序。参数非法为 400，未知来源为 404。归档保留的历史仍可通过已知来源 ID 访问。旧内部写接口 `/update`、`/scut/edit_headers` 及旧触发抓取接口均不再对外提供。
