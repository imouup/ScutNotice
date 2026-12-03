# 网站来源插件 · SDK v1

一个网站（或有独立 RSS 订阅的逻辑栏目）就是一个来源插件。插件 ID 就是来源 ID，不能在后台重新绑定到另一个网站。复用解析或网络辅助函数没问题，但实际入口和配置由各站点自己决定。例如内置的 `jw`、`xy` 共用教务处的解析函数，依然是两个独立来源。

## 快速上手：离线演示插件

在仓库根目录，假设已安装 `requirements.txt`：

```bash
sandbox=$(mktemp -d)
mkdir -m 700 "$sandbox/plugins"
cp -R examples/source_plugins/demo-library "$sandbox/plugins/"
export SCUTNOTICE_PLUGIN_DIR="$sandbox/plugins"
export SCUTNOTICE_DB="$sandbox/app.sqlite3"
export SCUTNOTICE_ADMIN_PASSWORD='仅用于本地演示的密码'
python -m scutnotice serve --no-worker --port 8080
```

打开 `http://127.0.0.1:8080/admin`，找到「示例图书馆（演示数据）」，配置并试抓。默认读内嵌样例，不联网。试抓给出两条示例（可用下拉只预览其中一类）；不会登记来源、写入通知或启动计划。保存后来源仍暂停，手动启用后，运行调度器才会抓取。要验证完整链路又不访问其他真实站点，先在后台暂停其他已开启的内置来源，然后在同一环境另开 `python -m scutnotice worker`。查看 `/rss/demo-library/demo-library_1.rss`。

无需重启即可验证热插拔：把目录移到插件目录外，刷新后台会显示插件已卸下，原订阅与历史仍可查；把相同 ID 的兼容目录移回后，已启用来源恢复定时抓取。建议用临时数据库演示，不要把示例数据发布到正式站点。

## 包结构

```text
<SCUTNOTICE_PLUGIN_DIR>/
  my-campus-site/
    manifest.json
    plugin.py
```

可从 [示例包](examples/source_plugins/demo-library) 开始。目录名必须和清单中的 `id` 一致；2–40 字节小写字母、数字、连字符或下划线，首位为字母。不要借用已发布来源、内置来源或存量 RSS/HTML 的 ID。

| 清单字段 | 用途 |
| --- | --- |
| `id` / `name` / `description` | 稳定来源 ID、后台名称与可选描述。ID 同时决定已有订阅路径，修改 ID 就创建另一来源。 |
| `version` / `apiVersion` | 版本号如 `1.0.0`，当前 SDK 接口版本为整数 `1`。 |
| `configVersion` | 默认 `1`。修改字段语义、必填项或配置格式后不兼容时应递增。旧配置会阻止抓取，后台重新试抓并保存才生效。 |
| `url` / `fetchUrls` | 来源公开主页及精确 HTTPS 请求地址列表。仅列出已批准公开地址，无凭据及片段；不得指向内部服务。 |
| `defaultIntervalMinutes` | 默认 60 分钟，范围 5–10080。 |
| `feeds` | 可选的数字分类字符串到名称的映射，例如 `{"1":"通知公告"}`。0 始终为聚合订阅；已发布的分类编号应保持稳定。 |
| `fields` | 配置表单。每项包含 `key`、`label`、`type`，可选 `required`、`default`、`placeholder`；类型为 `text`、`number`、`checkbox`、`select`。文本可带 `maxLength`，数字可带 `min` 和 `max`，下拉提供 `choices: [{value,label}]`。未声明字段不保存。 |

`plugin.py` 提供 `fetch(source, client)`。其中 `source` 包含 `id`、`name`、`url` 和通过清单校验的 `options`；`client.get()` 获取第一个批准地址，`client.get(url, params=…)` 可请求清单中的另一个精确地址。它不会跟随跳转，不携带校园凭据，不读取系统代理，并有限时、大小和请求次数上限；试抓最多 2 次请求，调度抓取最多 8 次。若网站需要别的可信依赖，由部署者提前安装；服务不会自行安装 Python 包。

返回 `scutnotice.plugin_sdk.notice(id, title, url, published_at=None, tag="0")` 产生的通知。请使用能跨刷新保持稳定的 ID 与公网文章地址，不要返回内部详情、授权链接或 Cookie。可用 `rss_notices(data, base_url)` 解析 RSS/Atom，或用自己的站点解析器。返回未在清单声明的分类会被视为错误。可选的 `validate_options(options)` 做跨字段校验，务必快速、确定且没有副作用；格式变化时抛异常，不要猜测。抓取器同样应该无副作用，也不要启后台线程。不要吞掉页面结构错误后返回误判为空的列表；用不含私密信息的 `SourceError` 描述运营可处理的问题。

## 安装与信任

只有部署者能安装、更新、卸载插件。后台只能配置已安装来源，没有上传、远程安装、从仓库 URL 安装或运行任意代码的能力。插件是**可信 Python 服务端代码，不是沙箱**；不要直接运行未审查的社区代码。上述出站保护适用于使用 SDK HTTP 辅助时，不能约束直接调用操作系统或第三方 HTTP 客户端的受信插件。部署时建议运行在独立低权限账号下，在网络层拦截内网/元数据地址，并限制插件树及上级目录的写权限。插件目录、清单及入口不能是符号链接，且不能被组或其他用户写入。

发布时在同一文件系统先把新包准备在隐藏暂存目录中，再移动到最终 ID（替换时先把旧目录移出）。运行中读取新清单和入口的内容摘要；相同发布内容不重复执行入口，变更加载新模块，不复用旧模块对象。旧任务的结果如果发现插件已移除或内容已变，则丢弃，不覆盖历史。需要锁定或更换 Python 依赖时，应正常走运维发布，而非依赖插件目录热替换。

丢失、不兼容或格式错误的插件会在后台有明确状态，不会自动清除数据库中的来源、历史、已有 RSS 地址或分类，并不应被当成功抓取。重新安装相同 ID 的兼容版本后，仍处于启用状态的来源会恢复计划。初次安装只展示为「待配置」；部署者保存配置后手动启用。
