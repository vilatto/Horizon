# 本地信源管理 Web UI

这是 aiohttp + 原生 HTML/CSS/JavaScript 的本地配置编辑器，没有数据库、构建步骤、登录平台或后台抓取。**仅用于 loopback 或可信 LAN；不要端口转发或直接暴露到公网。** LAN HTTP 不是加密传输，不在网页上传凭据。

## 启动

在已有 Horizon 环境中运行（`--no-sync` 保留已安装的 Twitter 等可选依赖）：

```bash
uv run --no-sync python -m src.web.server \
  --host 127.0.0.1 --port 8088 \
  --workspace "$PWD" \
  --config data/config.json \
  --allow-rss-origin http://127.0.0.1:1200 \
  --allow-rss-origin http://127.0.0.1:1201
```

打开 `http://127.0.0.1:8088/`。需要 LAN 时将 `--host` 改为机器**具体的可信 LAN 地址**；拒绝 `0.0.0.0` / `::` 通配绑定。Host 只接受启动 host 与 loopback 名称，不接受任意域名。workspace 固定解析 profile 路径；config 相对 workspace 或绝对路径，不能由 API 修改。

服务不自动读取 `.env`、cookie 或认证文件；`${ENV}` 由服务进程已继承的环境解析，仅用于内存校验。启用项缺少依赖环境引用时给出脱敏错误，不会偷偷替换为空串；停用项保留未设置引用原文，不因此阻塞编辑其他来源，改为启用时重新校验。`sources` 以外的引用（例如 Slack token、AI 地址）不要求在 UI 进程中设置，保留原文。用户需要在服务端原有启动环境配置变量，不能通过网页上传。固定 `api_key_env` 等字段名称本身不要求调用 AI 或检查凭据。

## 功能

- RSS、GitHub、Reddit subreddits/users、Telegram channels：新增、编辑、删除、行开关；Reddit/Telegram 同时有组开关。已关闭的 Telegram 不会因为编辑其他来源而启用。
- Hacker News 是单例：编辑条数、最低平台分、category、profile 和开关；“删除”使用停用，不创建第二个单例。
- X/Twitter：组开关、category/profile，用户/关键词文本列表（每行一个字符串，移除行即删除）。**不创建模型不存在的单项 enabled。** 不修改 mode、cookie 路径、actor 或凭据。
- Bluesky、OpenBB、GDELT、Google News、已退休的 OSS Insight：只提供父开关与明确的只读能力提示；其他已有字段保留。不宣称可完整编辑这些适配器。
- profile 支持默认、auto、单个 profile 或候选列表；候选表示择一分类，不是重复投递。候选只读当前固定配置目录，不暴露提示词。
- category 单独编辑；RSS extractor 提供内置及当前配置的名称，不能修改 extractor 定义或凭据。部分提取器运行时仍要求服务端配置 API 凭据。
- 分组、搜索、删除确认、撤销草稿、离页提醒、校验、显式整批保存，以及未保存/保存中/成功/失败反馈。无 localStorage、CDN、外部脚本或遥测。
- RSS URL **一律不回显**（包括公开 URL），已有行留空表示保留；输入新地址表示替换。新地址只接受 HTTP(S)、无 userinfo/query/fragment，或完整 `${ENV}` 引用。私有订阅 URL 在服务端维护。不对 URL 做自动归一化、去重或列表合并。

## 保存及冲突

API：

- `GET /api/sources`：安全白名单视图、revision、CSRF token、profile/extractor 候选与表单能力。
- `POST /api/sources/validate`：`{base_revision, operations}`，仅内存合并及 Config/ProfileRegistry 校验。
- `PUT /api/sources`：同一 payload，全部成功或不提交；只对来源字段做白名单 add/update/delete 操作。
- `POST /api/sources/test`：`{base_revision, url}` 或 `{base_revision, index}`，一个草稿 RSS 或当前 RSS 行；不保存。

操作示例：

```json
{"base_revision":"<GET 返回的 revision>","operations":[{"action":"update","target":"rss","index":0,"fields":{"enabled":false,"profile":["tech-news","tech-blog"]}}]}
```

修改/校验/测试都要求 `Content-Type: application/json`、准确同源 `Origin` 和 `X-CSRF-Token`；不设置跨域 CORS。所有响应 no-store，错误不含原配置、异常堆栈、私有 URL 或路径。静态根固定为 `src/web/static` 的三个文件，不服务仓库/data。

保存持有 `<config>.web-ui.lock` 的 FileLock：**锁内重新读盘 → revision 比对 → raw JSON 局部合并 → 完整模型/profile 校验 → 独立首次备份 → 同目录临时文件 fsync/保留原权限 → atomic replace → 读回确认**。保存的是 raw 候选，不是 model_dump，不会展开后回写 env 引用或重建 ai/processing/digest 子树。未知字段未编辑就原样保留；若当前模型 forbid 某个未来字段，会拒绝保存而非静默清洗。排版会更新，不承诺字节级相同。

首次备份为 `<config>.web-ui.bak`，0600，仅第一次创建，不覆盖；不会覆盖原 `config.json.bak`。后续备份策略是固定初始快照而非版本历史。临时文件失败会清理，原配置权限保持。读回失败会报错，不声称保存成功；replace 已完成的异常读回情形应在服务端检查文件。没有目录 fsync，不承诺断电后的绝对耐久性。

409 表示另一窗口/程序已修改文件；草稿保留，需要重新加载后人工合并。只有该 UI 使用此锁；wizard/外部编辑器不合作时仍存在最终检查与替换之间的竞态。**保存期间不要同时运行其他配置写入方**。不承诺已运行 pipeline 热更新；影响后续启动或显式重新加载配置的任务。

## RSS 测试的精确边界

**不是通用公网 URL 测试器。** 只允许启动参数明确选择的 `http://127.0.0.1:1200` / `http://127.0.0.1:1201` origins；默认一个都不允许。不接受其他端口、localhost 别名、私网网段、metadata、IPv6、本地文件、任意公网 URL、userinfo、query、fragment。配置其他公开 feed 没问题，但“测试”明确返回不支持，不伪成功。

固定数字 loopback 地址因此不经过 DNS，不存在公网 DNS 预检/重绑定的宣传或不完整实现。仅一次请求：不使用环境代理、Cookie、认证头，不跟随任何重定向（最大跳转 0），不接受压缩响应，响应上限 2 MiB，连接 3 秒、读取 5 秒、HTTP 总计 10 秒、外层 11 秒；全服务最多一个并发测试，忙时 429。只解析 RSS/Atom XML 结构、统计条目，拒绝 DTD/实体，不返回条目标题/正文。

不会下载 enclosure/音频、提取文章正文、调用 extractor、评分、消息发送或写入摘要/mcp-runs。未检查时间窗口、日期可用性、文章可读性或模型效果；合法空 feed 返回 0 条，不等于故障。其他平台没有网络测试按钮。UI 的网络限制不改变现有 pipeline 的抓取策略，也不更改本地 Qwen 地址。

## 验证

所有写入测试使用 pytest 临时配置；测试不依赖实际用户配置、凭据或真实 RSSHub 服务：

```bash
uv run --no-sync pytest tests/test_web_sources.py tests/test_web_api.py tests/test_web_probe.py \
  tests/test_storage.py tests/test_profiles.py tests/test_source_config.py -q -o addopts=''
node --check src/web/static/app.js
```

覆盖安全投影、未知字段/env/Qwen/profile/digest 保留、CRUD、候选路由、显式校验无写入、原始备份保护/权限、原子失败清理、并发 CAS、Host/Origin/CSRF/JSON/static 边界、脱敏错误、RSS 白名单及不保存、并发限制、超时、零条 Atom、无效 XML/HTML/DTD/UTF-16 实体、压缩/超大响应及重定向不跟随。

浏览器验收应使用临时 fixture：添加 RSS → 编辑/停用 → 草稿测试反馈 → 显式保存/刷新确认 → 删除保存；检查冲突反馈、撤销、桌面与手机视口。本文不将 API 测试冒充真实部署/浏览器验收；由部署者单独完成。不需要运行整个 Horizon pipeline。

## 本机部署

以 systemd 用户服务 `horizon-ui.service` 运行，启动器为 `~/apps/horizon-ui/start.sh`，端口 8088，只绑定启动器中写明的可信 LAN 地址。修改 Python 代码后执行 `systemctl --user restart horizon-ui.service`。
