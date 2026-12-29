# AI 前沿简报

一个可独立部署的 AI 新闻早晚报服务。服务从 RSS/Atom、公开 X 账号、GitHub 热榜和版本发布记录收集候选内容，调用 OpenAI 兼容的大模型生成结构化日报，默认把窗口内全部不同链接按渠道整理成中文报纸，验证来源和时间后归档，并向配置的机器人渠道发送通知。

项目不依赖 Codex Agent、第三方 Python 包或独立数据库服务。SQLite 用于保存任务、调度状态、新闻池批次和前两期日报副本。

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

### 新闻源

默认使用 **渠道全收录**（`selection.mode = "channels"`）。旧配置缺少此字段时也使用全收录。新闻池收录各启用来源返回的窗口内、带有效链接和时间的全部动态，忽略单源、整批和成稿条数上限。不同链接的同题报道、同仓库多版本、仅标题的版本、个人观点与线索全部保留。相同链接只列一次，标出其他来源。GitHub 热榜仍独立展示。实际覆盖范围取决于订阅源返回的内容与上游可用性。

- 按来源分栏，栏内时间倒序。Tibo 的帖子在“重置观察”栏置顶，保留原帖与署名，未明确说明的动作不视为重置。版本更新集中放在一般报道之后。阅读页可用目录跳到对应栏目。
- 启用 `@thsottiaux` 后会同时核对 Codex Reset 的公开帖子归档，校验原帖链接、发帖时间与帖子 ID，按原帖链接去重。即使 Follow Builders 已收录部分帖子，快照生成时间早于截稿时间时仍会标记滞后。第三方归档也可能延迟。
- 模型分批翻译和整理，无权选稿、打分或替换链接、署名、时间。缺少模型密钥、请求异常、编号重复、返回缺失时，受影响的记录使用原文摘录。只提供标题或链接的记录明确标注信息不足。时间为来源记录时间，媒体转述和个人观点不代表独立核实。
- 正式任务仍按期号归档和防重。新稿含 `layout: "channels"`，每条包括 `channel`、`label`，可有 `original`、`also`，无需强行填写影响。旧归档保持原版样式。历史批次重编只能恢复已采集的条目。要解除原有采集上限，请重新采集。
- 首条新闻前的导读由当期素材生成，概括两三件具体变化。模型不可用时，改用不同渠道的原始标题。阅读页、Markdown 和飞书共用同一段导读。阅读页顶部显示渠道数和条数，完整的截稿窗口保存在归档和 Markdown 中。
- 飞书和离线预览默认使用“标题速览”（`headlines`）。按整期顺序展开前三个渠道，其余渠道和附带的热榜默认折叠。点击标题可读原文。后台也可选择带正文的 `focus` 或 `full`。长稿按渠道、条目分页，导读只出现一次，所有卡片预检后顺序发送。任一张结果不确定或中途被拒绝则停止并保留待核对标记，避免整期重发。
- 标题速览接近单卡上限时，同一栏目下重复的标签会移至栏标题，并合并相邻的排版区块。所有原文链接、时间和署名仍保留，整期放不下时再分页。

可在“后台配置 → 简报模式”切换回 **AI 精选**（`curated`）。下面的数量上限、评分、线索排除、仓库限制和历史查重仅在精选模式下生效。

```json
"source_pool": {
  "enabled": true,
  "max_candidates": 80,
  "default_max_items": 12,
  "sources": [
    {
      "id": "openai",
      "name": "OpenAI News",
      "url": "https://openai.com/news/rss.xml",
      "enabled": true,
      "tier": "official",
      "max_items": 8
    },
    {
      "id": "my-source",
      "name": "我的来源",
      "url": "https://example.com/feed.xml",
      "enabled": false,
      "tier": "analysis",
      "max_items": 4
    }
  ]
},
"selection": {
  "mode": "channels",
  "min_score": 7,
  "min_items": 1,
  "target_items": 8,
  "max_items": 15,
  "prefer_tiers": ["official", "release", "analysis", "priority_x", "curated_x"]
}
```

`tier` 可用 `official`、`release`、`analysis`、`curated_x`、`priority_x`、`custom` 或 `discovery`。`max_items` 限制单个源的入池数量，`max_candidates` 限制整批总量。日报的 `min_items` 是期望最低条数，`target_items` 是证据充足时优先达到的目标，`max_items` 是上限，三者须依次递增或相等，最多 15 条。

内置来源新增 SGLang、Triton、Qwen Code、PaddleOCR 和 LeRobot 的 GitHub Releases，以及 Simon Willison 原创文章、vLLM Blog 和量子位。未指定来源列表时自动使用内置池。已有自定义来源的用户可在“后台配置 → 新闻池”选择未添加的内置源，点击“添加所选内置源”，核对并保存。已有同 ID 或同地址的配置会保留，包括已停用的来源。

- 同一链接来自多个渠道时，先选有正文的可用来源，再优先官方与版本发布，之后比较优先级和摘要长度。原文、时间和署名始终取自同一条记录，任务面板列出同链接来源。
- `discovery` 表示“仅线索”。Hacker News 的投稿时间不能确定原文首发时间，vLLM 博客 RSS 的时间精度存疑，量子位可能转述更早的消息，在精选模式中均只供查阅。来自 hnrss.org 的订阅、缺少正文的条目、只重复版本号的构建和标题含 nightly 的版本也按线索处理。在精选模式中，线索只使用剩余容量，不参与自动评分、选稿和补选，人工采用前须另核对一手原文。Hugging Face Daily Papers 使用论文自身的发布时间。

X 账号使用 `https://x.com/<账号>` 格式。服务通过公开时间线接口读取，不需要登录、Cookie 或密码。公开时间线可能触发限流，因此默认层使用 GitHub Actions 生成的 Follow Builders X精选 JSON 作为聚合补充，并保留 `@thsottiaux` 的单账号兜底。直连返回 `429` 时，服务会按账号从 Follow Builders 快照自动回退，同时在渠道状态中标记 `upstream_error=rate_limited` 和 `fallback=follow-builders-x`。Tibo 的帖子作为一手动态：编辑必须区分新模型、版本/权重变化和 reset，不得把 reset 推断成新模型。默认来源按 `official`、`release`、`analysis` 和 `curated_x` 分层，精选模式下每个源有独立条数上限，避免高频 X 帖子挤掉官方更新。已有自定义来源列表或旧版 RSS 列表时，沿用原有配置。

默认池还包含 arXiv `cs.AI`、`cs.LG`、`cs.CL` 和 `cs.RO` RSS。论文源用于发现研究进展，日报仍要求核对论文原文、版本和是否为预印本；GitHub、Hugging Face、Hacker News 等热榜只用于发现，不替代一手证据。知乎热榜、微博热搜和普通媒体聚合不作为默认证据源，除非能回溯到官方公告、论文或代码发布。

GitHub 生成的聚合 JSON 只用于发现和补充线索，候选仍保留原始帖子链接。官方公告、正式 release 和项目原始 changelog 的优先级高于 X 或媒体二次报道。每次采集都会记录各源的成功、条数和失败原因，便于定位某个账号是否被限流。

用户也可以通过接口新增新闻源：

```powershell
curl.exe -X POST http://127.0.0.1:8080/api/sources `
  -H "Authorization: Bearer $env:AI_NEWS_AUTH_TOKEN" `
  -H "Content-Type: application/json" `
  -d '{"id":"my-source","name":"我的来源","url":"https://example.com/feed.xml","enabled":true}'
```

接口会校验 `id`、名称、URL 和重复项，并以原子方式更新 `config.json`。配置了 `source_pool.sources` 后只使用已启用的条目。清空或全部停用会阻止生成。旧版 `news_sources` 仍兼容，未设置时使用默认新闻池。

### 可选的 AI 精选模式

精选模式的初审默认开启，最低 **7 分**。旧配置未填写 `selection.min_score` 时也使用 7 分，已明确设置的值保持不变。在“后台配置 → 简报模式”可将门槛设为 1–10 的整数，填 0 可关闭初审。“测试生成”会展示初审明细。每批最多 40 条，额外调用模型一次，重选时重新评分。

| 维度 | 分值 | 判断依据 |
| --- | --- | --- |
| 实际影响 | 0–4 | 哪些人的能力、成本、使用方式或约束发生变化 |
| 新增事实 | 0–3 | 与近 14 天标题、摘要相比有什么进展，时间是否在本期窗口内 |
| 证据 | 0–3 | 现有材料能否直接支持事实，是否仅有转述或推测 |

程序校验候选编号和各分项，再求和。证据不足 2 分、实际影响或新增事实为 0 分、总分低于门槛的条目都排除。同一事件保留证据最强的一条，证据相同时比较总分，再按来源偏好决定。仅将通过的原始候选交给编辑模型复审。复审可以少选或不选，补选沿用同一批通过的候选，成稿按得分排序，不设分类配额。评分遗漏、编号越界或分项错误时停止生成。

测试预览、生成和批次重选的响应中包含 `screening`。开启初审后，`reviews` 记录每条候选的分项、理由和处理结果。“送审”表示进入复审，最终结果见 `issue.items`。评分信息不写进公开日报或通知。模型只能评估已采集的材料，无法独立核实网页全文。

本功能参考了 [Horizon 的筛选流程](https://github.com/Thysrael/Horizon/blob/746636a825e737408178eb0a34d0ce55a13e160c/src/processing/selection.py) 和 [来源配置](https://github.com/Thysrael/Horizon/blob/746636a825e737408178eb0a34d0ce55a13e160c/data/config.github.json)，沿用本项目的标准库、模型接口和归档格式。

### 仓库更新与精选模式补选

标准的 GitHub `releases.atom` 地址会优先通过同一仓库的 Releases API 核对 `published_at` 和预发布标记。API 不可用时，渠道状态显示上游异常，回退的 Atom 条目只供查阅。旧批次中缺少发布元数据的 GitHub Atom 条目也仅作为线索。

采集仍保留同一项目的多个版本，供编辑比较。精选模式自动选稿按原始链接中的 GitHub 仓库归组，每期每个仓库最多 1 条，优先实际影响最大的变化，不按最新版本号截取。首轮不足目标时保留已选条目，排除已选仓库后从剩余候选中补选一次，证据不足可少发。旧批次重选也会排除来自热榜的候选。此限制不影响单独展示的完整热榜。

关闭初审时，若两轮编辑都未选稿，兼容模式仅可保留一条附带说明的非预发布版本更新。开启初审后关闭该兜底。部分渠道异常且最终无可用稿件时停止生成。

### GitHub 热榜

默认启用 GitHub Trending 全语言日榜，并保存原榜返回的全部项目。已有自定义来源列表的用户可在“后台配置 → 新闻池”点击“＋ GitHub 热榜”。选择日榜、周榜或月榜，编程语言留空代表全部，也可以填写 `python`、`typescript`、`c++` 等。可以配置多个榜单，保存后在任务面板刷新或采集。

- 阅读页的“GitHub 热榜”（`/reader#trending`）按原始排名展示仓库链接、简介、语言、Star、Fork 和周期内新增 Star。时间标注的是北京时间采集时刻。多个榜单可通过下拉框切换。
- 任务面板的“仅刷新热榜”只更新服务端的榜单缓存。无须模型密钥，不会改变选题批次或触发通知。命令 `python -X utf8 news.py trending` 还会同步更新离线 `index.html`。发布或重建阅读页时也会嵌入当前榜单快照。
- 热榜每次保存 GitHub 原榜返回的全部项目，并在 `trending` 字段单独返回；热榜不会进入 AI 新闻候选池。新闻池只处理 RSS、版本发布和其他新闻来源。
- `kind` 为 `github_trending`，`since` 可选 `daily`、`weekly` 或 `monthly`，`language` 指定编程语言。`max_items` 仅为旧配置兼容字段，不再截断热榜。
- 榜单获取失败时保留同一筛选条件下的上次成功结果，并显示提示。该次采集会在“当前新闻池 → 渠道状态”显示榜单错误；已获取的排名仍然可读。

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
- 每期按日期和版次独立归档、调度和推送。精选模式生成和发布均核对同日另一版及近 14 天的标题和原文链接，忽略常见跟踪参数。模型还会参考历史标题合并同一事件。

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

在“后台配置 → 通知渠道”勾选“附带 GitHub 热榜”，或在对应渠道中设置 `"include_trending": true`。飞书示例配置勾选此项，未指定时仍默认关闭。日榜来自“新闻池”里启用的 GitHub 全语言日榜。

飞书的“公开阅读页地址”可填入 `"reader_url": "https://news.example.org/reader"`，替换为实际公开地址，留空则不显示入口。导读下方的“阅读本期网页版”会打开对应日期和版次。附带热榜时，旁边的链接直达网页上最近更新的榜单。卡片末尾折叠展示推送时的榜单快照，点项目名打开原仓库。旧版 `feishu.local.json` 也支持这两个字段。

- 飞书三种卡片模板都支持折叠热榜，钉钉、企业微信、Slack 和 Discord 使用文末附录。通用 Webhook 在原有 JSON 字段之外附加 `trending` 数组，包含榜单链接、筛选条件、采集时间、刷新状态和上榜仓库。没有可用快照时省略该字段。
- 附带所有已启用榜单及每榜全量项目，标注缓存的采集时间。最近一次刷新失败时显示上次成功快照。渠道全收录模式下，飞书卡片空间不足时自动分页，保留全部新闻和项目。其他单条消息模板优先保留新闻正文。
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
│  ├─ service.py          新闻池采集 → AI 选题 → 校验 → 发布 → 调度
│  ├─ channels.py         渠道全收录、分批中文整理和原文回退
│  ├─ screening.py        批量初审、评分校验和事件合并
│  ├─ web.py              HTTP API 和管理页面
│  ├─ feeds.py            RSS/Atom/GitHub/X 采集与渠道状态
│  ├─ trending.py         GitHub 热榜解析、筛选和公开展示字段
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
└─ index.html             生成的阅读入口
```

根目录只保留启动入口、配置、文档、模板和业务数据。核心逻辑都在 `core/`，入口文件不包含业务实现。

## 新闻池与 AI 编辑

系统按两个边界工作。采集层读取 `source_pool.sources`，按来源类型抓取候选，原文时间在程序内统一为北京时间。每次采集都写入 SQLite 的 `source_pool_batches`，同时保存候选原文、渠道成功失败状态和上游警告。AI 编辑层只读取指定批次里的候选，返回候选编号，程序再绑定不可变的原文链接和发布时间。这样可以先只采集，查看池子和渠道健康度，再修改 `selection` 后从同一批内容重选，不必重复请求上游。

管理面板的“新闻池”页配置总开关、候选总上限、单源默认上限和来源明细。“简报模式”页选择默认的渠道全收录或 AI 精选，精选模式可配置日报条数、重点兴趣、排除偏好和来源分层优先级。公开 X 账号不需要 X 账号密码、Cookie 或登录态。直连 X 可能限流，Follow Builders 作为聚合补充。任何聚合源变旧、部分失败或限流都会显示在批次状态中，不会被伪装成完整采集。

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
python -X utf8 news.py select --batch 1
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
- 加 `--include-trending` 可临时附带热榜缓存，不更改渠道设置。渠道全收录可分卡附带热榜。没有可用快照时不会发送要求附带榜单的测试。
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
- `POST /api/pool/select` 从指定批次生成草稿，不重新联网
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
