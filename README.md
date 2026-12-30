# AI 前沿简报

一个可独立部署的 AI 新闻早晚报服务。网页先展示本期精选，也可以切换到按渠道组织的全量新闻库。机器人和新稿 Markdown 仅包含精选。原始链接、署名、时间和同题报道保存在完整归档中。

项目不依赖 Codex Agent、第三方 Python 包或独立数据库服务。SQLite 用于保存任务、调度状态、新闻池批次和前两期日报副本。

## 快速开始

```powershell
python -X utf8 -m core.admin
python -X utf8 app.py
```

第一条命令在本机交互设置管理员账号和至少 12 个字符的密码。没有默认密码，未设置时无法登录。忘记密码或更换账号时重新运行，旧会话随即失效。账号和加盐密码哈希保存在已忽略的 `admin.secret`，登录会话保存在服务内存，8 小时后或服务重启时失效。

- 打开 `http://127.0.0.1:8080/admin` 登录。首次保存会创建 `config.json`。在“新闻池”中管理信息源，按需配置模型、通知与调度。各页签独立保存，下次任务读取新值。
- 模型 API Key、Webhook 和签名密钥只显示配置状态。留空保留原值，输入新值替换，勾选清除可删除文件中的值。更换模型地址时请重新输入密钥。服务端配置文件含明文凭据，请限制文件访问权限。
- 在“通知渠道”添加机器人后需主动启用。若已有旧版飞书配置，首次保存通知页会切换为新渠道列表，旧文件保留。保存其他页签不影响旧配置。
- `/dashboard` 为登录后可用的任务面板，可生成草稿、生成并发布、查看服务状态与近期任务。
- 后台的“测试生成”以点击时刻为截稿时间，用已保存的新闻源和模型现场生成早报或晚报预览。可自动选择最近截稿的版次，也可手选。测试窗口沿用该版次的常规时长，手选未启用的版次时回看 24 小时。结果显示在页面上，正式草稿、归档和通知均不受影响。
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

### 精选和全量新闻库

- 网页默认展示精选。切换到「全量新闻库」可查看原始渠道、论文公告类型和同仓库其他版本。按渠道分批展开，搜索仍覆盖所有期次和所有原文。公开阅读页可用 `/reader?issue=2026-12-30&view=all` 直接打开指定期号的全量视图。
- 先保留全部有效链接，在中文整理时分别判断实际影响和证据情况。常规报道和线索会再分批独立复审，参考过去 14 天标题，合并同一进展的多条报道。安全事件单独识别。线索保留归属，不能只靠转载次数升级成确认消息。论文和版本分别按初审结果提名最多 20 条参与复审。复审失败时保留初审，无模型时使用本地规则。
- Tibo 置顶最多 3 条，今日必读最多 5 条，前沿动态最多 15 条，值得关注、研究精选、开源更新各最多 5 条。各栏不凑数。每个仓库在开源更新中最多占一条，其余版本保留在网页。研究精选不收仅有修订公告的论文。arXiv 的时间为订阅公告时间，分别标注新稿、跨列和修订。
- 任务面板当前新闻池会显示已生成批次的逐条筛选结果。测试生成可展开查看原始目录和筛选记录。旧版按渠道归档缺少精选索引时，展示和通知会从原稿派生受限的精选视图，并尽可能从同一期保存的采集批次恢复论文公告类型。原归档和防重记录不变。
- 新稿 `items` 保留所有来源，`selection` 为按展示顺序排列的精选引用，如 `[{"id":2,"section":"今日必读","related":[5]}]`。编号从 1 开始，禁止重复和越界。相关记录只在网页展开。空数组表示本期无精选，不推送。通知模板、分页、测试和旧版飞书入口都只处理精选。启用多渠道配置后旧版飞书直接发送入口停用，防止绕过渠道开关。

### 新闻源

新闻池收录已启用来源在截稿窗口内返回的所有有效链接。同题报道、同仓库多个版本、简短动态和只有标题的记录都会保留。系统按规范化后的链接去重，多个来源指向同一链接时保留其他来源的名称。GitHub 热榜独立展示。实际覆盖范围取决于来源返回的数据和上游可用性。

- 按来源分栏，栏内时间倒序。Tibo 的帖子在“重置观察”栏置顶，保留原帖与署名，未明确说明的动作不视为重置。版本更新集中放在一般报道之后。阅读页可用目录跳到对应栏目。
- 启用 `@thsottiaux` 后会同时核对 Codex Reset 的公开帖子归档，校验原帖链接、发帖时间与帖子 ID，按原帖链接去重。即使 Follow Builders 已收录部分帖子，快照生成时间早于截稿时间时仍会标记滞后。第三方归档也可能延迟。
- 模型分批翻译和整理，链接、署名和时间由程序绑定。缺少模型密钥、请求异常、编号重复、返回缺失时，受影响的记录使用原文摘录。只提供标题或链接的记录明确标注信息不足。时间为来源记录时间，媒体转述和个人观点不代表独立核实。
- 正式任务仍按期号归档和防重。新稿含 `layout: "channels"`，每条包括 `channel`、`label`，可有 `original`、`also`，无需强行填写影响。旧归档保持原版样式。历史批次重编只能恢复已采集的条目。来源有更新时可重新采集。
- 导读优先取今日必读和前沿动态。模型不可用时，改用精选标题。阅读页、Markdown 和飞书共用同一段导读。完整的截稿窗口保存在归档和 Markdown 中。
- 飞书和离线预览默认使用“标题速览”（`headlines`），展开前三个精选栏目，其余栏目和附带的热榜默认折叠。点击标题可读原文。后台也可选择带正文的 `focus` 或 `full`。长稿按精选栏目、条目分页，导读只出现一次，所有卡片预检后顺序发送。任一张结果不确定或中途被拒绝则停止并保留待核对标记，避免整期重发。
- 标题速览接近单卡上限时，同一栏目下重复的标签会移至栏标题，并合并相邻的排版区块。所有原文链接、时间和署名仍保留，整期放不下时再分页。

#### 管理来源

未配置来源列表时使用内置新闻池。可在“后台配置 → 新闻池”中添加、启用或停用来源，也可以在 `config.json` 中维护来源列表。以下示例仅启用一个来源。

```json
{
  "source_pool": {
    "enabled": true,
    "sources": [
      {
        "id": "my-source",
        "name": "我的来源",
        "url": "https://example.com/feed.xml",
        "kind": "rss",
        "tier": "official",
        "priority": 80,
        "enabled": true
      }
    ]
  }
}
```

- `kind` 指定采集方式，包括 RSS、Atom 版本发布、GitHub Releases、公开 X 账号、JSON 和 GitHub 热榜。内置来源及字段示例见 `core/sources.json`。
- `tier` 标记来源类别，可取 `official`、`release`、`analysis`、`aggregated_x`、`priority_x`、`custom` 或 `discovery`。`discovery` 代表线索，按来源注明时间和信息范围。
- `priority` 用于安排来源顺序和确定同一链接的主要署名。链接重复时优先使用带正文的记录，再考虑来源类型、顺序权重和摘要长度。正文、发布者与时间来自同一条记录。
- X 账号地址使用 `https://x.com/<账号>`。公开时间线触发限流时，系统尝试从 Follow Builders 的聚合快照中读取该账号的帖子，渠道状态会显示限流和回退信息。
- GitHub 版本使用发布记录的公开时间。Hugging Face Daily Papers 使用论文自身的发布时间。上榜、转发或编辑时间不能替代原始发布时间。
- 部分渠道采集失败时，保留成功渠道的内容并在导读中说明。若全部失败，或出现异常且没有采集到新闻，则停止生成，保留已有归档。

也可以通过以下命令新增新闻源。

```powershell
curl.exe -X POST http://127.0.0.1:8080/api/sources `
  -H "Authorization: Bearer $env:AI_NEWS_AUTH_TOKEN" `
  -H "Content-Type: application/json" `
  -d '{"id":"my-source","name":"我的来源","url":"https://example.com/feed.xml","enabled":true}'
```

接口会校验 `id`、名称、URL 和重复项，并以原子方式更新 `config.json`。配置了 `source_pool.sources` 后只使用已启用的条目。清空或全部停用会阻止生成。旧版 `news_sources` 仍兼容，未设置时使用默认新闻池。

### GitHub 热榜

默认启用 GitHub Trending 全语言日榜，并保存原榜返回的全部项目。已有自定义来源列表的用户可在“后台配置 → 新闻池”点击“＋ GitHub 热榜”。选择日榜、周榜或月榜，编程语言留空代表全部，也可以填写 `python`、`typescript`、`c++` 等。可以配置多个榜单，保存后在任务面板刷新或采集。

- 阅读页的“GitHub 热榜”（`/reader#trending`）按原始排名展示仓库链接、简介、语言、Star、Fork 和周期内新增 Star。时间标注的是北京时间采集时刻。多个榜单可通过下拉框切换。
- 任务面板的“仅刷新热榜”只更新服务端的榜单缓存。无须模型密钥，不会改变采集批次或触发通知。命令 `python -X utf8 news.py trending` 还会同步更新离线 `index.html`。发布或重建阅读页时也会嵌入当前榜单快照。
- `kind` 为 `github_trending`，`since` 可选 `daily`、`weekly` 或 `monthly`，`language` 指定编程语言。所有上榜项目通过 `trending` 字段单独返回。
- 采集失败时保留同一榜单的上次成功结果，在“当前新闻池 → 渠道状态”显示错误。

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
- 每期按日期和版次独立归档、调度和推送。

手工制稿运行 `python -X utf8 news.py brief`，按返回的 `draft` 路径保存文件。可用 `--edition morning` 或 `--edition evening` 指定已启用版次。草稿保留 `date`、`edition`、`after`、`through`，并填写 `"layout": "channels"`、导读 `note` 和 `items` 数组。每条含 `channel`、`label`、`title`、`category`、`summary`、`source`、`url` 和带时区的 `published_at`。可选字段为 `impact`、`original`、`also` 和 `evidence`。早报沿用 `YYYY-MM-DD.json`，晚报用 `YYYY-MM-DD-evening.json`。手动发送指定日期的晚报时加 `--edition evening`。

### 通知渠道

`notifications` 支持同时配置多个渠道：

- `feishu` 飞书自定义机器人
- `dingtalk` 钉钉自定义机器人
- `wecom` 企业微信机器人
- `slack` Slack Incoming Webhook
- `discord` Discord Webhook
- `webhook` 通用 HTTPS Webhook

每个渠道按 `id + 期号` 独立防重。旧的 `feishu.local.json` 仍可兼容，但新项目建议统一使用 `config.json`。

在“后台配置 → 通知渠道”勾选“附带 GitHub 热榜”，或在对应渠道中设置 `"include_trending": true`。飞书示例配置勾选此项，未指定时仍默认关闭。日榜来自“新闻池”里启用的 GitHub 全语言日榜。

飞书的“公开阅读页地址”可填入 `"reader_url": "https://news.example.org/reader"`，替换为实际公开地址，留空则不显示入口。导读下方的“阅读本期网页版”会打开对应日期和版次。附带热榜时，旁边的链接直达网页上最近更新的榜单。卡片末尾折叠展示推送时的榜单快照，点项目名打开原仓库。旧版 `feishu.local.json` 也支持这两个字段。

- 飞书三种卡片模板都支持折叠热榜，钉钉、企业微信、Slack 和 Discord 使用文末附录。通用 Webhook 在原有 JSON 字段之外附加 `trending` 数组，包含榜单链接、榜单周期和语言、采集时间、刷新状态和上榜仓库。没有可用快照时省略该字段。
- 附带所有已启用榜单及每榜全量项目，标注缓存的采集时间。最近一次刷新失败时显示上次成功快照。飞书卡片空间不足时自动分页，保留全部新闻和项目。其他单条消息模板优先保留新闻正文。
- `python -X utf8 news.py feishu preview` 默认沿用首个已启用飞书渠道的阅读页和热榜设置。可加 `--include-trending --reader-url https://news.example.org/reader` 在本地预览两项功能，无须配置机器人。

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
│  ├─ service.py          新闻采集、整批成稿、发布和调度
│  ├─ channels.py         渠道全收录、分批中文整理和原文回退
│  ├─ editorial.py        事件去重、独立复审、精选索引及通知内容隔离
│  ├─ web.py              HTTP API 和管理页面
│  ├─ feeds.py            RSS/Atom/GitHub/X 采集与渠道状态
│  ├─ trending.py         GitHub 热榜解析、缓存和公开展示字段
│  ├─ sources.json        内置默认来源池
│  ├─ llm.py              OpenAI 兼容接口
│  ├─ notify.py           多渠道通知
│  ├─ db.py               SQLite 持久化和归档同步
│  ├─ feishu*.py          飞书卡片适配
│  └─ templates/          内置通知模板
├─ archive/               正式 JSON 归档
├─ daily/                 Markdown 日报
├─ drafts/                结构化草稿
├─ reader.html            阅读页模板
└─ index.html             本地生成的阅读入口
```

根目录只保留启动入口、配置、文档、模板和业务数据。核心逻辑都在 `core/`，入口文件不包含业务实现。

## 新闻池与 AI 编辑

每次采集都在 SQLite 的 `source_pool_batches` 中保存原文、渠道状态和上游警告。进入任务面板后，可以先“只采集新闻池”，再“从当前池生成草稿”。后者使用已保存的整批素材，保留原始链接和发布时间，无需再次请求新闻源。

预览、生成和按批次成稿的响应通过 `editing` 返回渠道数 `channels`、收录数 `included`、中文整理数 `edited` 和原文摘录数 `fallback`。只有标题或链接的记录也计入收录数。

`index.html` 和 `feishu-preview.html` 是本地生成的页面，含动态榜单快照，不纳入版本控制。首次启动服务时会从归档生成缺失的阅读页。也可用 `python -X utf8 news.py rebuild` 离线重建，已有日报和推送状态保持不变。

## SQLite

服务启动时会把前两期归档同步到 `ainews.db` 的 `digest_issues` 和 `digest_items` 表。新闻池批次也保存在同一数据库中。也可以手动执行：

```powershell
python -X utf8 news.py sync
```

SQLite 文件、配置文件、机器人密钥、`.env` 文件和发送状态目录都已加入 `.gitignore`，不会进入 Git。

## CLI

```powershell
python -X utf8 news.py brief
python -X utf8 news.py trending
python -X utf8 news.py collect
python -X utf8 news.py pool
python -X utf8 news.py compose --batch 1
python -X utf8 news.py publish drafts/YYYY-MM-DD.json
python -X utf8 news.py rebuild
python -X utf8 news.py sync
python -X utf8 news.py notify check
python -X utf8 news.py notify send --date YYYY-MM-DD
python -X utf8 news.py notify send --date YYYY-MM-DD --test --channel feishu-main
python -X utf8 news.py notify send --date YYYY-MM-DD --test --channel feishu-main --draft --include-trending
```

`notify send --test` **会实际发送标有「【测试】」的消息**。每次执行都可发送，不读写正式防重记录，也不发布或覆盖归档。多个渠道启用时必须用 `--channel` 指定其中一个 ID，可先运行 `notify check` 查看。仅预览、不发消息请使用 `feishu preview`。

- 默认测试指定日期的归档；加 `--draft` 则校验并使用同一期的草稿，缺失或不匹配时不会改发归档。晚报加 `--edition evening`。
- 加 `--include-trending` 可临时附带热榜缓存，不更改渠道设置。长稿可以分卡附带热榜。没有可用快照时不会发送要求附带榜单的测试。
- 旧版飞书机器人可用 `feishu send --date YYYY-MM-DD --test` 测试归档。正式发布和普通手动发送仍按渠道和期号防重；全部已发时返回 `already_sent`，结果不明时保留待核对状态，不自动重发。

## API

`GET /api/trending` 公开返回已启用榜单的缓存。读取时不请求 GitHub，不提供新闻池原文、渠道名称或后台配置。

后台配置接口 `GET/POST /api/admin/config` 仅接受管理员登录会话。下列原有业务接口可用登录会话或已配置的 Bearer Token 访问，未设置 Token 时禁止匿名调用。浏览器会话的写操作须使用同源 JSON 请求并带 `X-Ainews-Admin: 1`。

`POST /api/admin/preview` 仅接受管理员登录会话。请求字段 `edition` 可用 `auto`（默认）、`morning` 或 `evening`。返回测试窗口、采集状态和生成结果。

- `GET /api/status` 服务状态
- `GET /api/jobs` 最近任务
- `GET /api/issues` SQLite 中前两期日报
- `GET /api/sources` 当前新闻源
- `POST /api/sources` 新增新闻源
- `GET /api/pool` 当前期号和最近采集批次
- `POST /api/trending/refresh` 仅刷新热榜缓存
- `POST /api/pool/collect` 只采集新闻池，不调用模型
- `POST /api/pool/compose` 从指定批次生成草稿，无需重新采集
- `POST /api/generate` 重新采集并生成草稿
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
