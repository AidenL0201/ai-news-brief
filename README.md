# AI 前沿简报

一个可独立部署的 AI 新闻早晚报服务。服务从 RSS/Atom 新闻源收集候选内容，调用 OpenAI 兼容的大模型生成结构化日报，经过时间窗口、分类、链接和查重校验后归档，并向配置的机器人渠道发送通知。

项目不依赖 Codex Agent、第三方 Python 包或独立数据库服务。SQLite 用于保存任务、调度状态和前两期日报副本。

## 快速开始

```powershell
python -X utf8 -m core.admin
python -X utf8 app.py
```

第一条命令在本机交互设置管理员账号和至少 12 个字符的密码。没有默认密码，未设置时无法登录。忘记密码或更换账号时重新运行，旧会话随即失效。账号和加盐密码哈希保存在已忽略的 `admin.secret`，登录会话保存在服务内存，8 小时后或服务重启时失效。

- 打开 `http://127.0.0.1:8080/admin` 登录。首次保存会创建 `config.json`。先配置模型和信息源，再按需配置通知与调度。各页签独立保存，下次任务读取新值。
- 模型 API Key、Webhook 和签名密钥只显示配置状态。留空保留原值，输入新值替换，勾选清除可删除文件中的值。更换模型地址时请重新输入密钥。服务端配置文件含明文凭据，请限制文件访问权限。
- 在“通知渠道”添加机器人后需主动启用。若已有旧版飞书配置，首次保存通知页会切换为新渠道列表，旧文件保留。保存其他页签不影响旧配置。
- `/dashboard` 为登录后可用的任务面板，可生成草稿、生成并发布、查看服务状态与近期任务。
- `/`、`/reader` 和 `/daily/` 下的日报 Markdown 公开可读。

## 配置

所有服务配置集中在根目录 `config.json`。示例见 `config.example.json`。

### 模型

```json
{
  "api_key": "YOUR_KEY",
  "base_url": "https://api.openai.com/v1",
  "model": "gpt-4o-mini",
  "timeout": 120
}
```

也可以使用环境变量 `AI_NEWS_API_KEY`、`AI_NEWS_BASE_URL`、`AI_NEWS_MODEL`、`AI_NEWS_HOST`、`AI_NEWS_PORT` 和 `AI_NEWS_AUTH_TOKEN`。

### 新闻源

新闻源不再写死在业务流程里。可以在 `config.json` 的 `news_sources` 数组中添加任意 RSS 或 Atom 地址：

```json
"news_sources": [
  {
    "id": "openai",
    "name": "OpenAI News",
    "url": "https://openai.com/news/rss.xml",
    "enabled": true
  },
  {
    "id": "my-source",
    "name": "我的来源",
    "url": "https://example.com/feed.xml",
    "enabled": false
  }
]
```

用户也可以通过接口新增新闻源：

```powershell
curl.exe -X POST http://127.0.0.1:8080/api/sources `
  -H "Authorization: Bearer $env:AI_NEWS_AUTH_TOKEN" `
  -H "Content-Type: application/json" `
  -d '{"id":"my-source","name":"我的来源","url":"https://example.com/feed.xml","enabled":true}'
```

接口会校验 `id`、名称、URL 和重复项，并以原子方式更新 `config.json`。显式设置 `news_sources` 后只使用已启用的条目。清空或全部停用会阻止生成。未设置时使用旧版 RSS 列表或默认来源。

### 定时任务

调度器随 Web 服务启动。编辑 `config.json` 中的 `schedule`，下例启用早晚两期。

```json
"schedule": {
  "enabled": true,
  "mode": "both",
  "morning_time": "08:00",
  "evening_time": "18:00",
  "timezone": "Asia/Shanghai",
  "publish": true
}
```

- `mode` 可选 `morning`（默认，仅早报）、`evening`（仅晚报）或 `both`（早晚报）。
- 默认按北京时间早 08:00、晚 18:00 启动采集和生成，完成后推送。时间采用 24 小时制 `HH:MM`，双报须早报在前。旧版 `schedule.time` 仍可指定早报时间，显式设置 `morning_time` 优先。
- 默认关闭调度。启用后每 20 秒检查一次，服务重启时仅处理当天最近到点的一期。生成失败后间隔 10 分钟重试，下一期到点后停止重试上一期。`publish: false` 只生成草稿。通知渠道独立启用，推送失败不会自动补发。手动发布会立即处理当期通知。
- 新配置的截稿时间比推送时间早 30 分钟。单报覆盖上一次截稿到本次截稿，双报默认早报覆盖昨日 17:30 至今日 07:30，晚报覆盖今日 07:30 至 17:30，均不含起点、含终点。沿用旧版北京时间单早报配置且推送不早于 07:30 时仍于 07:30 截稿。
- 每期按日期和版次独立归档、调度和推送。生成和发布均核对同日另一版及近 14 天的标题和原文链接，忽略常见跟踪参数。模型还会参考历史标题合并同一事件。

手工制稿运行 `python -X utf8 news.py brief`，按返回的 `draft` 路径保存文件。可用 `--edition morning` 或 `--edition evening` 指定已启用版次。草稿保留 `date`、`edition`、`after`、`through`，另填 `items` 数组，空列表须附 `note`。每条含 `title`、`category`、`summary`、`impact`、`source`、`url` 和带时区的 `published_at`。早报沿用 `YYYY-MM-DD.json`，晚报用 `YYYY-MM-DD-evening.json`。手动发送指定日期的晚报时加 `--edition evening`。

### 通知渠道

`notifications` 支持同时配置多个渠道：

- `feishu` 飞书自定义机器人
- `dingtalk` 钉钉自定义机器人
- `wecom` 企业微信机器人
- `slack` Slack Incoming Webhook
- `discord` Discord Webhook
- `webhook` 通用 HTTPS Webhook

每个渠道按 `id + 期号` 独立防重。旧的 `feishu.local.json` 仍可兼容，但新项目建议统一使用 `config.json`。

## 架构

```text
根目录
├─ app.py                 Web 服务兼容入口
├─ news.py                CLI 兼容入口
├─ config.example.json    配置示例
├─ ainews.service.example systemd 示例
├─ core/                  核心应用包
│  ├─ admin.py            管理员账号、会话和配置校验
│  ├─ config.py           配置读取和新闻源管理
│  ├─ digest.py           日报领域规则、校验、归档、CLI
│  ├─ service.py          采集 → 模型 → 校验 → 发布 → 调度
│  ├─ web.py              HTTP API 和管理页面
│  ├─ feeds.py            RSS/Atom 采集
│  ├─ llm.py              OpenAI 兼容接口
│  ├─ notify.py           多渠道通知
│  ├─ db.py               SQLite 持久化和归档同步
│  ├─ feishu*.py          飞书卡片适配
│  └─ templates/          内置通知模板
├─ archive/               正式 JSON 归档
├─ daily/                 Markdown 日报
├─ drafts/                结构化草稿
├─ reader.html            阅读页模板
└─ index.html             生成的阅读入口
```

根目录只保留启动入口、配置、文档、模板和业务数据。核心逻辑都在 `core/`，入口文件不包含业务实现。

## SQLite

服务启动时会把前两期归档同步到 `ainews.db` 的 `digest_issues` 和 `digest_items` 表。也可以手动执行：

```powershell
python -X utf8 news.py sync
```

SQLite 文件、配置文件、机器人密钥、`.env` 文件和发送状态目录都已加入 `.gitignore`，不会进入 Git。

## CLI

```powershell
python -X utf8 news.py brief
python -X utf8 news.py publish drafts/YYYY-MM-DD.json
python -X utf8 news.py rebuild
python -X utf8 news.py sync
python -X utf8 news.py notify check
python -X utf8 news.py notify send --date YYYY-MM-DD
```

## API

后台配置接口 `GET/POST /api/admin/config` 仅接受管理员登录会话。下列原有业务接口可用登录会话或已配置的 Bearer Token 访问，未设置 Token 时禁止匿名调用。浏览器会话的写操作须使用同源 JSON 请求并带 `X-Ainews-Admin: 1`。

- `GET /api/status` 服务状态
- `GET /api/jobs` 最近任务
- `GET /api/issues` SQLite 中前两期日报
- `GET /api/sources` 当前新闻源
- `POST /api/sources` 新增新闻源
- `POST /api/generate` 生成草稿
- `POST /api/publish` 生成并发布

## 服务器部署

Linux 可以使用 `ainews.service.example`：

```bash
sudo cp ainews.service.example /etc/systemd/system/ainews.service
sudo systemctl daemon-reload
sudo systemctl enable --now ainews
```

生产环境建议监听 `127.0.0.1`，使用 Nginx 或 Caddy 反向代理，启用 HTTPS，覆盖转发头 `X-Forwarded-Proto: https` 以启用 Secure Cookie。仅在需要脚本调用业务接口时设置高强度 `auth_token`。不要将项目目录作为静态站点暴露。

## 测试

```powershell
python -B -X utf8 -m unittest discover -s tests -v
```
