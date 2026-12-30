# MapsLead AI

Google Maps 海外企业线索采集 + 官网邮箱/社媒富化 + AI 分析（公司定位与“AI 能帮这家公司解决什么问题”）+ 中文 Web UI + CSV / Excel / JSON 导出。

面向外贸、跨境服务与 AI 解决方案销售团队：把抓取到的海外本地企业整理成可直接用于开发信与客户沟通的结构化线索。

---

## 功能一览

- **线索采集**：按关键词/地区或自定义搜索词抓取 Google Maps 企业列表与详情（名称、类目、电话、官网、地址、评分、评论数、价格区间、营业时间、经纬度、Plus Code、Maps 链接等）。
- **官网富化**：异步抓取企业官网（含 contact/about 页面），提取邮箱、6 大社媒账号（Facebook / Instagram / LinkedIn / X / TikTok / YouTube）及网站标题、简介。
- **AI 分析**：
  - 默认直连内网免密模型；其他服务未配置 API Key 时使用**本地规则**（行业映射 + 口碑/线上基础定位 + 3–4 条结合门店信号的具体 AI 机会）；
  - 配置 API Key 后调用任意 **OpenAI 兼容**大模型（DeepSeek / OpenAI / 通义千问 / 自定义），严格 JSON 输出，失败自动回退本地规则。
- **Mail Task**：从采集任务选择企业，批量生成草稿，逐封审核中文方案、模拟案例和英文邀约，手动登记反馈并复用优选话术。可在「设置」中配置多个发件邮箱账号，审核后选择其中一个作为发件人直接发送；系统不自动发信、不自动收信。
- **离线演示模式**：内置 12 家虚构海外企业（3 个查询 × 4 家），无需联网、无需 API Key，约 5–10 秒模拟完整抓取/富化/分析流程。
- **任务队列**：单 worker 队列、实时进度与日志、支持取消（保留已入库结果）、服务重启自动把中断任务标记为失败。
- **导出**：CSV（UTF-8 BOM）、XLSX（样式/冻结首行/筛选/列宽/换行/数值格式）、JSON（英文键，保留数组与对象），内置公式注入防护。
- **Web UI**：无构建步骤、无外网 CDN 的界面（`app/static/`），内置中文 / 英文两种语言，可全局设置并按浏览器切换。

---

## 目录结构

```
app/
  config.py          路径、LLM 设置读写（data/settings.json）、打码工具
  schemas.py         请求模型 TaskCreate / SettingsUpdate
  db.py              SQLite（tasks / results / logs / mail_versions），短连接
  mail.py            邮件工作台、版本审批、反馈、话术库、发送 API
  auto_send.py       行业自动发规则、调度器与指标聚合
  keywords.py        行业关键词发现：Google 搜索建议 + 专业工具直达链接
  hooks.py           邮件意向钩子：地址编码、公开回调与通知列表
  mail_content.py    草稿生成、模拟案例、规则预评与优化
  mail_accounts.py   发件邮箱账号配置（data/mail_accounts.json）与 SMTP 连接/发送
  ai.py              本地规则分析 + OpenAI 兼容 LLM 分析 + 连接测试
  demo_data.py       12 家虚构演示企业 + demo 导出辅助
  exporter.py        CSV / XLSX / JSON 导出（固定中文表头与防公式注入）
  manager.py         TaskManager：队列、worker、demo/live 流程、取消
  main.py            FastAPI 路由、静态文件、lifespan、/api/health 探测
  scraper/           抓取模块：utils.py（纯函数）、enrich.py（官网富化）、maps.py（Playwright）
  static/            前端：index.html / styles.css / app.js / mail.js / auto_send.js / hooks.js
  static/i18n.js     多语言运行时（t / apply / setLang）
  static/locales/    语言包：{语言}.{core,app,mail,autosend,hooks}.js
run.py               uvicorn 启动入口（默认 127.0.0.1:8000，支持 --host/--port）
scripts/
  export_demo.py     生成并校验 examples/demo_results.{csv,xlsx,json}
  remote.py          部署辅助脚本
examples/            演示导出文件（demo_results.csv / .xlsx / .json）
tests/               测试（test_backend_core.py 为后端测试）
data/                运行时数据（SQLite、settings.json、mail_accounts.json），已加入 .gitignore
```

---

## 环境要求与安装

- Python 3.11（Windows PowerShell 与 Linux 均可）
- 依赖见 `requirements.txt`：fastapi、uvicorn、pydantic、httpx、openpyxl、beautifulsoup4、lxml、playwright

```powershell
cd "D:\david\google_ maps_scraper"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Playwright 默认使用本机已安装的 Edge / Chrome（channel 回退顺序：`SCRAPER_BROWSER_CHANNEL` 环境变量 → 默认 Playwright Chromium → `msedge` → `chrome`），一般无需额外下载浏览器；如确实需要内置 Chromium，可执行 `python -m playwright install chromium`。

---

## 启动

```powershell
python run.py                      # http://127.0.0.1:8000
python run.py --port 8080          # 修改端口
python run.py --host 0.0.0.0 --port 8000
```

启动后终端会打印访问地址；浏览器打开 `http://127.0.0.1:8000` 即为中文界面，`/docs` 为交互式 API 文档。

空库启动时任务列表为空，不会自动创建演示任务。已有任务和结果（包括旧版演示记录）会保留。新任务默认使用**真实抓取（live）**：填写关键词和地区或完整搜索词后提交。调用 `POST /api/tasks` 时可省略 `demo`，例如 `{"queries":["bookstores in Toronto, Canada"]}`。

运行时数据默认保存在项目根目录 `data/`（`app.db` 与 `settings.json`）。可用环境变量 `MAPS_DATA_DIR` 指向其他目录，避免污染现有数据：

```powershell
$env:MAPS_DATA_DIR = "D:\temp\mapslead_data"
python run.py
```

---

## 离线演示模式（仅手动运行）

演示模式**完全离线**，不访问 Google、不调用任何外部 API，也不需要 API Key。

- 内置 3 个查询 × 4 家 = 12 家虚构海外企业：
  - `coffee shops in Berlin, Germany`（精品咖啡/烘焙/咖啡批发/早午餐）
  - `dental clinics in Sydney, Australia`（综合牙科/正畸/家庭牙科/隐形矫正）
  - `plumbing services in Austin, Texas, USA`（管道维修/紧急管道/热水器与疏通/漏水检测）
- 在界面点击「运行离线演示」，或调用 `POST /api/tasks` 传入 `{"demo": true}`，会新建任务并模拟 5–10 秒的搜索 → 官网富化 → 入库 → AI 分析进度，同时持续写入日志。
- 演示企业的 `is_demo=1`、`analyzed_by="演示数据（预置 AI 分析）"`，导出时“数据来源”为 `演示数据（虚构示例）`。

> **免责声明**：12 家演示企业及其名称、地址、电话、域名（`.example`）、社媒账号、评分与评论数**全部为虚构示例**，仅用于功能演示。请勿将其用于真实联系、营销或冒充任何真实商家。

生成/刷新示例导出文件：

```powershell
python scripts/export_demo.py
```

会生成并校验 `examples/demo_results.csv`、`.xlsx`、`.json`（12 行，28 列，表头顺序固定）。

---

## 真实抓取（Live 模式）

在界面填写关键词（keywords）与地区（locations），或直接填写搜索词（queries），设置每词最大结果数与并发后创建任务。

**查询词构建规则**：

1. `queries` 非空时优先直接使用；
2. 否则 `keywords × locations` 组合为 `"{keyword} in {location}"`；
3. 只有 `keywords` 时直接使用关键词；
4. 自动去重（不区分大小写）、最多 100 个；没有任何有效查询时 API 返回 `400`。

**流程**：逐个搜索词搜索列表 → 逐条抓取详情（详情失败时用列表信息兜底）→ 去重入库 → 官网富化（httpx 异步，按 `concurrency` 分批并发，出站走同一代理）→ AI 分析（已配置大模型时并发 4，否则用本地规则）。

**网络与代理**：

- 本机需要直接或通过代理访问 Google Maps（`www.google.com` / `maps.google.com`）。网络或访问受限时请查看任务日志。**真实抓取失败或结果不足时，不会切换到演示模式，也不会用示例补齐结果。**
- 代理在任务参数 `proxy` 中填写，例如 `http://user:pass@host:port`。API 响应与任务 `params` 中的代理密码会打码为 `user:***@host`；原始代理仅保存在进程内存中，用于本次抓取与官网富化，不写入数据库/日志。
- 验证码/异常流量会被识别为被拦截（`ScraperBlocked`）并提前终止搜索。
- 单个关键词失败会自动重试一次并继续后续关键词；所有关键词都没有结果时任务标记为 `failed`。
- 取消任务：在检查点中断，已入库的结果会保留，任务状态变为 `cancelled`。
- 服务重启时，遗留的 `queued` / `running` 任务会被自动标记为 `failed`（“服务重启，任务中断”）。

> `/api/health` 并行检查服务器能否获取 `https://www.google.com/maps` 的地图页面：`google_reachable` 表示直连，`google_proxy_reachable` 表示经服务器本机固定代理 `http://127.0.0.1:7890` 访问。两项都是布尔值，各限时 3 秒，缓存约 60 秒。探测不使用环境或任务代理，不接受自定义地址，也不会自动切换任务代理。超时、重定向、验证码或异常页均视为不可达；探测成功不保证抓取成功，请以任务日志为准。

---

## LLM 设置（AI 分析）

默认配置：

| 项目 | 默认值 |
| --- | --- |
| Base URL | `http://10.210.33.99:8000/v1` |
| Model | `deepseek-v4.1-flash` |
| API Key | 空（内网预设免密） |

仅上述地址与模型组合支持免密分析。内网服务使用明文 HTTP 直连，不走环境代理，不发送 Authorization。真实任务会将商家资料发给模型，请仅在可信内网使用。`configured=true` 表示已配置，不代表网络可达；连接失败时分析回退本地规则。若只想本地分析，请切换到其他服务并清空 Key。

升级不会改写已保存的配置。若仅设置 `LLM_API_KEY` 或旧配置含 Key 但没有明确的 Base URL，系统继续使用 `https://api.deepseek.com/v1`，未指定模型时沿用 `deepseek-chat`。使用 OpenAI 时请明确设置 `LLM_BASE_URL=https://api.openai.com/v1` 或在界面填写该地址，并同时提供 OpenAI 的 Key。

常见 OpenAI 兼容服务配置示例：

| 服务 | Base URL | Model 示例 |
| --- | --- | --- |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |
| 通义千问（DashScope 兼容模式） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| 自定义（vLLM / Ollama / OpenRouter 等） | 对应 `/v1` 地址 | 对应模型名 |

配置方式（任选其一）：

1. 在 Web 界面「设置」面板填写 Base URL / Model / API Key 并保存，可点击「测试连接」；
2. API：`PUT /api/settings`，例如 `{"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "api_key": "sk-..."}`；
   - 同一地址 `api_key` 留空保持原值；`clear_key: true` 清空 Key。切换地址不沿用旧 Key，保存内网预设会清空 Key；
   - `POST /api/settings/test` 可传临时地址、模型和 Key，切换地址不沿用旧 Key，测试不落盘，返回 `{ok, message, latency_ms}`。
3. 环境变量 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`（作为默认值；`data/settings.json` 中已保存的值会覆盖环境变量）。

安全说明：

- API Key 仅保存在 `data/settings.json`，接口只返回打码后的 `api_key_masked`（如 `sk-a…9f01`）；日志、错误信息与任务记录均不输出 Key。
- 请勿把 `data/` 提交到版本库或分享给他人。

分析行为：

- 大模型提示词要求**只依据提供的事实**，严格返回 JSON（中文 `industry`、`description`、`positioning`、`ai_opportunities` 3–4 条，以及 `outreach`）。新 live 分析在同一次请求中生成沟通草稿，独立校验，不因草稿缺失而丢弃有效分析。
- 解析兼容 ```` ```json ```` 代码块与前后缀文本；部分兼容服务不接受 `response_format` 时，遇到 HTTP 400 会自动去掉该字段重试一次。
- 任何异常（网络、鉴权、解析失败等）都会记录日志并回退本地规则，不会中断任务。
- 成功时 `analyzed_by = "AI 大模型 · {model}"`；本地规则为 `"本地规则"`。

本地规则（未配置模型或回退时）：

- 行业按类目/名称关键词映射：咖啡/餐饮、牙科/正畸、管道/水电/本地服务、酒店、美业、健身、法律、房产、汽修、零售；未命中时兜底为 `本地服务 · {Google Maps 类目}`。
- 公司定位结合城市、评分、评论数以及是否具备官网/邮箱/社媒。
- 3–4 条 AI 机会由「行业模板」+「信号规则」组合：无官网 → 建站与多语言落地页；有官网无邮箱 → 智能客服/线索收集；无社媒 → 社媒内容日历；评论多 → 评论洞察；高分高评 → 口碑素材；评论少 → 邀评；有邮箱 → 邮件营销自动化等。
- 公司介绍优先保留已有官网/Maps 简介；没有时用名称、城市、类目、评分、评论数、价格与联系方式拼成 2–3 句中文介绍。

---

## 多语种（界面语言与分析语言）

**界面语言**：内置简体中文（默认）与英文两种语言。

- 顶栏语言切换器只影响**当前浏览器**（记在 `localStorage`，切换后刷新页面生效）。
- 「设置 → 界面语言」是**全局默认**，保存在 `data/settings.json` 的 `ui_language` 字段；新浏览器首次打开按它显示。修改 LLM 配置不会重置该字段。
- 实现方式：`app/static/i18n.js` 是零依赖运行时；语言包在 `app/static/locales/{语言}.{core,app,mail,autosend,hooks}.js`。HTML 静态文案用 `data-i18n="键"` / `data-i18n-attr="placeholder:键"` 标记，JS 里用 `tr('键', {变量})`。新增语言只需再加一份语言包文件并在 `index.html` 里引用。

**分析语言**：新建任务的「高级设置 → 分析语言」可按任务覆盖，决定该任务 AI 分析结论（`industry` / `description` / `positioning` / `ai_opportunities`）的语言，存进任务 `params.lang`（`""` 表示跟随全局设置）。配置了模型时用对应语言的提示词，未配置模型时本地规则有英文版本。

当前限制：邮件方案/销售话术与规则预评（匹配度、可实施性等）仍只有中文；导出文件的 28 个表头固定中文。

---

## Mail Task：从草稿到反馈

1. 选择采集任务，按企业、行业、地区、邮箱、评分或审批状态筛选。一次选择 1–50 家企业生成邮件；重复生成不会覆盖已有稿件。没有邮箱也可先写草稿。
2. 逐封核对收件人、事实、英文主题与正文、中文方案、话术和案例，补充真实署名，保留模拟案例标识。匹配度、可实施性、商业价值、案例、话术、邀约分别占 25、20、20、15、10、10 分。**本地规则预评不是客户回复或业绩证明。**
3. 保存编辑或优化后须重新批准。仅已批准且未改动的正式稿可以发送或打开本机邮箱，长文可复制。发送需先在「设置」中配置发件邮箱账号，并在审核区选择发件人后点「发送邮件」；也可复制内容后用本机邮箱手动发送。系统不自动发信、不自动收信。演示任务只模拟审批与反馈，禁止外发。
4. 人工登记发送、正向、负向或预约反馈；备注只存本地，不传给模型。更新反馈只替换反馈相关建议，保留原稿的预评分、各项得分和原有评审建议，不按最新企业资料重新评估。改稿后反馈留在已批准旧版，新稿从无反馈开始。
5. 话术库仅收录正式任务中已批准且有正向反馈、已预约或预评至少 85 分的版本。**负反馈版本即使高分也不入库，历史记录仍保留。** 正向和预约优先，其次按预评分排序。请区分高分与真实反馈，尊重拒绝和退订。

邮件与备注保存在本机 SQLite，不改变采集结果导出。删除任务会一并删除其草稿、历史反馈及对应话术库记录。

### 发件邮箱账号（选择发件人）

1. 首页右上角「设置」→ 「发件邮箱账号」→ 添加账号：备注名、发件邮箱、协议/加密、SMTP 服务器、端口、用户名、密码或授权码，可勾选「设为默认发件账号」。
2. 协议三选一：`SMTPS · SSL/TLS`（隐式 TLS，通常 465）、`SMTP · STARTTLS`（升级加密，通常 587）、`SMTP · 明文`（本地或内网中继，通常 25）。
   - Outlook.com / Microsoft 365 个人邮箱已禁用基本认证（用户名+密码或应用密码），用密码登录会提示「认证失败：该邮箱服务器已禁用基本认证」；需改用 OAuth2，或换用支持应用专用密码/授权码的 SMTP 邮箱（如 Gmail 应用专用密码、QQ/163 邮箱授权码、Resend/SendGrid 等）。
   - Gmail 只接受「应用专用密码（App Password）」，不能用 Google 账号登录密码；需先在 Google 账号开启两步验证并生成 16 位授权码，用户名填完整邮箱地址。
   - 连接阶段 IPv4 优先并共享 12 秒预算（单地址最多 4 秒），测试/发送整次操作上限 30 秒，失败会尽快返回明确原因，不会挂到代理/Cloudflare 的 120 秒超时。
   - 认证固定只用一种机制（优先 PLAIN，其次 LOGIN）：Python 3.12 的 `smtplib.login()` 失败后会继续尝试服务器公布的每种机制，Gmail 会在第一次 AUTH 被拒后直接断线，把真实的 535 掩盖成 “Connection unexpectedly closed”。
3. 「测试连接」只做连通性与认证检查，不发信也不保存；「保存账号」立即写入本机 `data/mail_accounts.json`（密码仅存本机，接口只返回打码结果），编辑时密码留空表示保持不变。
   - 连不通时会自动在**同一主机**并行试 465/SMTPS、587/STARTTLS、25/明文三组握手（只握手、不登录、不发信），在设置里逐条列出通/不通，并给出「套用建议组合」按钮，可一键改成可用组合再测。
4. Mail Task 审核区底部有「发件账号」下拉，默认选中默认账号。「发送邮件」把所选账号写成 From 直接发出：仅限当前版本已批准、未改动、且非演示的企业；发送成功会写入新版本并把反馈记为「已发送」，发送失败会提示原因且不改动稿件。
   - 每次发送都会写任务日志：`发送邮件：收件人 ← 发件人（版本 vN）`、`发送成功/失败：…`，以及一段 `SMTP 会话：`（服务器回应与协议命令，`AUTH` 载荷打码、邮件正文不记录）。失败时同一段会话直接显示在邮件工作台顶部，不必再去翻日志。
5. 发送不等于客户回复，请仍需人工登记真实反馈；演示企业禁止外发。

### 意向钩子（客户点击意向通知）

1. 生成邮件草稿时，正文末尾/祝福语（如 `Best regards`）之前会自动插入一行钩子文案：`If you'd like to talk, click here to let us know: <钩子地址>`；优化稿件时若缺少钩子会补插，已包含则不重复。
2. 钩子地址形如 `{PUBLIC_BASE_URL}/api/hook/<token>`，token 用 base64url 编码 `task_id:result_id` 并以本机 `data/hook_secret` 做 HMAC 签名，一条地址唯一对应某个任务中的某家企业。部署到公网时用环境变量 `PUBLIC_BASE_URL`（可带子路径）指定对外前缀，未设置默认 `http://127.0.0.1:8000`。
3. 收件人点击链接或文字即记录一次意向回调，公开页面提示“已收到您的意向，我们将通知相关售前人员尽快与您联系。”。发送的 HTML 版本会把 `click here to let us know` 文字变成可点击链接。
4. 后台右上角「意向通知」铃铛显示未读徽标，新回调到达时弹出提示；点击铃铛打开回调列表，显示企业、收件人、主题、时间、IP/UA、来源页与来源任务，并可「查看任务」。打开列表后未读清零。
5. Mail Task 编辑器展示该企业的钩子地址和「复制钩子地址」按钮，可复制后粘贴到正文任意位置自由编辑。

## 导出字段（CSV / XLSX 固定 28 列）

| # | 中文表头 | 说明 |
| --- | --- | --- |
| 1 | 公司名称 | name |
| 2 | 行业 | 中文行业标签（AI/规则分析结果） |
| 3 | Google Maps 类目 | category |
| 4 | 公司介绍 | 中文介绍（优先保留已有官网/Maps 简介） |
| 5 | 公司定位 | 中文定位与线上基础概括 |
| 6 | AI 可解决的问题 | 多条用 `1. ...` 换行编号 |
| 7 | 电话 | phone |
| 8 | 邮箱 | 多个用 `; ` 连接 |
| 9 | 网址 | website |
| 10–15 | Facebook / Instagram / LinkedIn / X (Twitter) / TikTok / YouTube | 社媒链接 |
| 16 | 地址 | address |
| 17 | 评分 | 数值（XLSX 保留 1 位小数） |
| 18 | 评论数 | 整数 |
| 19 | 价格区间 | 如 `€€`、`$$` |
| 20 | 营业时间 | `Monday: 8:00 AM–6:00 PM; ...` |
| 21 | 纬度 | 数值（6 位小数） |
| 22 | 经度 | 数值（6 位小数） |
| 23 | Plus Code | plus_code |
| 24 | Google Maps 链接 | maps_url |
| 25 | 来源搜索词 | source_query |
| 26 | 数据来源 | 演示任务：`演示数据（虚构示例）`；真实抓取：`Google Maps` |
| 27 | 分析方式 | `本地规则` / `AI 大模型 · {model}` / `演示数据（预置 AI 分析）` |
| 28 | 抓取时间 | 本地时间 `YYYY-MM-DD HH:MM:SS` |

格式说明：

- **CSV**：UTF-8 with BOM（`utf-8-sig`），Excel 直接双击不乱码。
- **XLSX**：表头样式、冻结首行、自动筛选、预设列宽、长文本自动换行、评分/评论数/经纬度数值格式。
- **JSON**：对象数组，保留英文字段名，`emails` / `ai_opportunities` 为数组，`hours` / `extra` 为对象，`is_demo` 为 0/1。
- **公式注入防护**：CSV 中以 `= + - @` 开头的文本会在前面加 `'`（纯电话号码如 `+49 30 5550142` 保持原样）；XLSX 中对这类文本强制以字符串类型写入（不会被 Excel/openpyxl 当作公式）。
- 下载文件名 `mapslead_{task_id}.{csv|xlsx|json}`；任务暂无结果返回 `400`，任务不存在返回 `404`。

---

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | Web 界面（`app/static/index.html`，默认中文，可切英文） |
| GET | `/api/health` | `{app, version, google_reachable, google_proxy_reachable, llm_configured, llm_model, llm_engine_label}` |
| GET | `/api/settings` | `{base_url, model, api_key_masked, configured, engine_label, ui_language}` |
| PUT | `/api/settings` | 更新设置（仅同一非内网地址留空保留 Key；`clear_key=true` 清空；`ui_language` 设置全局默认界面语言） |
| POST | `/api/settings/test` | 测试 LLM 连通性 → `{ok, message, latency_ms}` |
| GET | `/api/tasks` | `{tasks: [Task]}`（按创建时间倒序，最多 100 条） |
| POST | `/api/tasks` | 创建任务 → `Task`（201）；无效查询返回 400 |
| GET | `/api/tasks/{id}` | 任务详情（含实时进度与计数） |
| POST | `/api/tasks/{id}/cancel` | 取消排队/运行中的任务，保留已有结果 → `Task` |
| DELETE | `/api/tasks/{id}` | 删除任务 → `{ok: true}`；排队/运行中返回 409 |
| GET | `/api/tasks/{id}/logs?limit=300` | `{logs: [{id, ts, level, message}]}` |
| GET | `/api/tasks/{id}/results?q=&limit=50&offset=0` | `{items: [Result], total, limit, offset}`，`q` 模糊搜索 |
| GET | `/api/tasks/{id}/export?format=csv\|xlsx\|json` | 附件下载；无结果 400，任务不存在 404 |
| GET | `/api/tasks/{id}/mail` | `{items: Candidate[]}`，全任务企业、当前 `mail`（未生成时为 `null`）与 `hook_url`（该企业的意向钩子地址） |
| POST | `/api/tasks/{id}/mail` | `{"result_ids":[1,2]}` → `{items: Mail[]}`，跨任务整批拒绝 |
| POST | `/api/tasks/{id}/mail/{result_id}` | 提交 `version` 和 `action`，返回最新 Mail；成功版本加一，过期返回 409，请刷新后核对 |
| GET | `/api/mail/library` | `{items: Mail[]}`，每条附 `name` 和 `industry`，排除演示 |
| GET | `/api/mail/accounts` | `{items: 邮箱账号[]}`，不含密码，仅 `password_masked` / `has_password` |
| PUT | `/api/mail/accounts` | `{"accounts":[...]}` 整体保存邮箱账号；`password` 留空表示沿用已保存的密码 |
| POST | `/api/mail/accounts/test` | `{"account":{...}}` 测试 SMTP 连接与认证 → `{ok, message, latency_ms}`；失败时附 `diagnosis`（各端口/协议通否）与 `advice`（建议组合）（不发信、不落盘） |
| POST | `/api/tasks/{id}/mail/{result_id}/send` | `{"version":1,"account_id":"..."}` 用所选账号作发件人发送 → 最新 Mail（附 `send_log` 会话记录）；未批准/演示返回 400，版本过期返回 409，发送失败返回 502 并在 detail 里附 SMTP 会话 |
| GET | `/api/auto-send/keywords?q=牙科` | Google 搜索建议相关词 + 专业工具链接：`{query, hl, gl, source("google"\|"local"), keywords, links, note}`；Google 不可达时自动退回本地扩展词；可选环境变量 `KEYWORD_PROXY` 指定代理 |
| GET | `/api/hook/{token}` | 公开意向钩子：记录一次意向回调并返回“售前人员将联系您”确认页；无效 token 或任务/企业不存在返回 404 页面 |
| GET | `/api/hooks/events?limit=100&offset=0&unread=false` | `{items, total, unseen}` 意向回调通知列表，每条含来源 `task_id`、`task_title`、`company`、`recipient`、`subject`、`ip`、`user_agent`、`referer`、`ts`、`seen` |
| POST | `/api/hooks/events/seen` | 标记回调为已读（可传 `{"ids":[...]}`，缺省全部） → `{ok, marked, unseen}` |
| GET | `/static/*` | 前端静态资源 |

邮件操作示例：`{"version":1,"action":"approve"}`。`edit` 须同时提交 `recipient, subject, body, solution, pitch, example` 六个字符串；`optimize` 优化已保存内容；`approve` 要求单个有效邮箱和完整内容；`feedback` 仅限已批准稿，须附 `feedback`（`none / sent / positive / negative / meeting`）与字符串 `note`。

`TaskCreate` 请求体字段（`app/schemas.py`）：

```json
{
  "keywords": ["coffee shop"],
  "locations": ["Berlin, Germany"],
  "queries": [],
  "max_results": 20,
  "enrich": true,
  "proxy": null,
  "headless": true,
  "demo": false,
  "concurrency": 6,
  "hl": "en",
  "gl": "",
  "lang": ""
}
```

- `demo: true` 时忽略其他输入，固定 12 家虚构演示企业。
- `max_results` 取值 1–300；`concurrency` 取值 1–12。
- `lang` 是任务级分析语言：`""`（默认，跟随全局界面语言）、`"zh-CN"`、`"en-US"`；只影响该任务的 AI 分析结论语言（英文正文邮件方案与话术仍为中文）。
- `Task` 字段：`id, title, mode, status, progress, message, error, params, total_queries, done_queries, places_found, enriched_count, ai_done_count, results_count, email_count, created_at, started_at, finished_at`（`params` 中的代理密码已打码）。
- `Result` 字段：`id, task_id, place_key, name, category, industry, description, positioning, ai_opportunities, phone, website, emails, facebook, instagram, linkedin, twitter, youtube, tiktok, address, rating, reviews, price, hours, latitude, longitude, plus_code, maps_url, source_query, is_demo, analyzed_by, extra, created_at`。

结果分页接口每条 `extra.outreach` 包含五个非空字符串：`solution`（中文方案）、`pitch`（中文销售话术）、`subject` 和 `body`（英文邮件主题和正文）、`source`（`本地规则` 或 `AI 大模型`，独立于 `analyzed_by`）。历史记录缺少草稿、演示数据或草稿格式异常时，读取时按行业和企业信息在本地生成，不调用模型、不回写。CSV / XLSX 列不变。

---

## 测试与自检

```powershell
python -m compileall app run.py scripts
python scripts/export_demo.py
python -m pytest -q tests/test_backend_core.py
```

- 后端测试覆盖：演示数据契约、启发式行业/信号规则、LLM JSON 解析与 400 重试、异常回退、导出格式与公式注入防护、TaskManager（demo 流程、取消保留结果、模拟 scraper 的 live 流程与失败原因）、FastAPI 全端点流程。
- 测试使用 `tmp_path` 隔离数据目录，不会写入 `data/`。也可自行设置 `MAPS_DATA_DIR` 到临时目录后启动 `python run.py --port 8765` 做端到端验证。
- 调试用环境变量 `MAPS_DEMO_SPEED`（默认 `1`）可缩放离线演示的模拟等待时间（例如 `0.1` 让演示更快结束）。

---

## 常见问题

- **无法访问 Google / 任务失败**：检查本机网络或代理是否可访问 Google Maps；查看任务日志与 `error` 字段。本机离线时请使用离线演示模式。
- **测试连接失败**：内网预设请核对地址、模型与内网路由；其他服务请填写对应的 API Key 再测试。
- **大模型返回格式异常**：系统会自动回退本地规则并在日志中记录原因（`analyzed_by=本地规则`），检查服务是否支持 Chat Completions 与所选模型名。
- **端口被占用**：`python run.py --port 8081` 换一个端口。
- **想清空所有数据**：停止服务后删除 `data/` 目录（或 `MAPS_DATA_DIR` 指向的目录）。

---

## 合规提醒

- 本工具仅用于收集**公开可获取**的企业信息。请遵守 Google Maps 服务条款及目标国家/地区的法律法规（如 GDPR、UK GDPR、CCPA/CPRA、CAN-SPAM、PECR 等），并尊重 `robots.txt` 与网站使用条款。
- 抓取到的邮箱与电话仅应用于**有合法商业依据**的 B2B 联络；发送营销邮件/短信前请确认当地对同意、告知与退订的要求，不得用于垃圾信息、骚扰或任何违法用途。
- 演示模式中的 12 家企业、名称、地址、电话（虚构 555 号段）、`.example` 域名、社媒账号与评论数据均为虚构，不得用于真实联系或对外冒充真实商家。
- 请妥善保管 API Key、代理凭据与 `data/` 目录，不要提交到代码仓库或公开分享。
