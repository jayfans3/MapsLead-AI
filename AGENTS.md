# MapsLead AI — 项目协作说明（所有 Agent 必读）

## 1. 项目是什么
Google Maps 海外企业线索采集 + 官网邮箱/社媒富化 + AI 分析（公司定位、"AI 能帮这家公司解决什么问题"）+ 中文 Web UI + CSV/Excel/JSON 导出。
用户会把抓出来的公司当作潜在客户，向它们销售 AI 解决方案，所以"分析结论"和"导出字段"与抓取本身同等重要。

技术栈：Python 3.11、FastAPI、uvicorn、Playwright（用本机已安装的 Edge/Chrome，channel 回退）、httpx、BeautifulSoup4/lxml、openpyxl、SQLite。
运行环境是 Windows（PowerShell），同时保持 Linux 兼容。

## 2. 当前环境限制（很重要）
- 验证抓取逻辑请用合成 HTML / 本地 fixture；Playwright 可用本机 Edge 打开 `set_content` 的合成页面测试。
- 演示模式（demo）必须完全离线可用，是当前验收重点。
- 不要读取或输出 `app/key.ini`（服务器密码）、不要打印 LLM API Key。代理密码/API Key 在日志与 API 响应中必须打码。
- 不要改动 `opencode.json`、`.opencode/**`、`app/key.ini`、`docs/竞品对比与差异化报告.txt`（除非任务明确要求）。

## 3. 目录与文件归属（写入边界）
```
app/config.py          已完成：路径、settings 读写、mask_secret/mask_proxy
app/schemas.py         已完成：TaskCreate、SettingsUpdate
app/db.py              已完成：SQLite（tasks/results/logs）；用短连接，勿破坏现有函数签名
app/ai.py              backend：启发式分析 + OpenAI 兼容 LLM 分析 + 连接测试
app/demo_data.py       backend：12 家虚构演示企业（3 个搜索词 × 4 家）
app/exporter.py        backend：CSV / XLSX / JSON 导出
app/manager.py         backend：TaskManager（队列、worker、live/手动 demo 流程、取消）
app/main.py            backend：FastAPI 路由 + 静态文件 + lifespan
app/mail.py            backend：Mail Task 工作台 API、审批版本、真实反馈、话术库、发件与发送
app/mail_content.py    backend：基于分析结果生成模拟案例、规则预评、优化建议
app/mail_accounts.py   backend：发件邮箱账号配置（data/mail_accounts.json）、SMTP 连接测试与发送
run.py                 backend：uvicorn 启动入口（默认 127.0.0.1:8000，--port 可改）
requirements.txt       已列出基础依赖，可补充
README.md              backend/lead：运行、配置、演示、部署说明
scripts/               scripts/remote.py 已存在；scripts/export_demo.py 可生成 examples
examples/              backend：demo_results.csv / .xlsx / .json
app/scraper/utils.py   scraper：URL/坐标/place_key/邮箱/社媒/城市等纯函数
app/scraper/enrich.py  scraper：httpx 异步官网抓取与邮箱/社媒/meta 提取
app/scraper/maps.py    scraper：Playwright 抓取 Google Maps
tests/test_scraper*    scraper；tests/test_backend* backend；tests/ 其余归 qa
app/static/            frontend：index.html / styles.css / app.js / mail.js / auto_send.js / hooks.js（无构建步骤、无外网 CDN）
app/static/i18n.js     frontend：多语言运行时（register / t / apply / init / setLang），勿改契约
app/static/locales/    frontend：语言包 {语言}.{core,app,mail,autosend,hooks}.js，新增语言只加文件并被 index.html 引用
```
被分配任务时只改自己负责的文件；需要别人改时在回报里说明。

## 4. 结果数据契约（results 表字段，所有模块统一使用）
```
place_key, name, category, industry, description, positioning,
ai_opportunities (list[str]), phone, website, emails (list[str]),
facebook, instagram, linkedin, twitter, youtube, tiktok,
address, rating (float|None), reviews (int|None), price, hours (dict 如 {"Monday": "8:00 AM–6:00 PM"}),
latitude, longitude, plus_code, maps_url, source_query,
is_demo (0/1), analyzed_by (str), extra (dict), created_at
```
- 初始抓取结果：`industry=""`、`positioning=""`、`ai_opportunities=[]`、`emails=[]`、`analyzed_by=""`。
- `analyze_company*` 返回：`{industry, description, positioning, ai_opportunities, analyzed_by}`。
  - `analyzed_by` 示例：`"本地规则"`、`"AI 大模型 · deepseek-chat"`。
  - heuristic 情况下 `description` 优先保留已有官网/maps 简介，没有则用事实拼一句中文介绍。
- 演示企业：3 个查询 `coffee shops in Berlin, Germany`、`dental clinics in Sydney, Australia`、`plumbing services in Austin, Texas, USA`，各 4 家，共 12 家。均为虚构示例，带完整中文定位与 3–4 条具体 AI 机会、电话、官网、邮箱、社媒、地址、评分、评论数、价格、营业时间、经纬度、plus_code。`is_demo=1`、`analyzed_by="演示数据（预置 AI 分析）"`。

## 5. 模块接口
### scraper
```python
# app/scraper/utils.py
build_search_url(query, hl="en", gl="") -> str
extract_coords_from_url(url) -> tuple[float|None, float|None]
extract_place_key_from_url(url) -> str
canonical_maps_url(url) -> str
normalize_website(url) -> str
domain_of(url) -> str
build_queries(keywords, locations, queries) -> list[str]   # 去重、最多 100；无 locations 时直接用 keywords
# app/scraper/enrich.py
async def enrich_company(client: httpx.AsyncClient, place: dict) -> dict
# 返回 {"emails": list[str] (最多 5，排序), "socials": {6 平台 key}, "website_title", "website_description", "fetch_status", "contact_pages"}
# app/scraper/maps.py
class ScraperBlocked(Exception): ...
class ScraperError(Exception): ...
class GoogleMapsScraper:
    def __init__(self, log=None, check_cancel=None, headless=True, proxy=None, hl="en", gl="")  # async context manager
    async def search_briefs(self, query: str, max_results: int) -> list[dict]  # {"href","name","place_key"}
    async def fetch_place(self, brief: dict, query: str) -> dict        # 完整 place dict
    def fallback_place(self, brief: dict, query: str) -> dict          # 详情失败时保留列表信息
```
要求：Playwright 使用 `channel` 回退顺序 `[env SCRAPER_BROWSER_CHANNEL, None, "msedge", "chrome"]`；自定义 Chrome UA（避免 HeadlessChrome 导致评论数/营业时间缺失）；拦截 image/media/font；处理 consent；检测验证码/异常流量抛 `ScraperBlocked`；feed 滚动到上限或到底；详情页用健壮选择器（`data-item-id`、`h1.DUwDvf`、`F7nice`、`MW4etd`、`UY7F9` 等）并带兜底。
官网富化：httpx 流式读取、≤1.5MB、超时、同站 contact/about 最多 3 页、只抓公网地址（`ENRICH_ALLOW_PRIVATE=1` 时放开供测试）、过滤垃圾邮箱、Cloudflare cfemail 解码、社媒排除分享/登录链接并规范化。

### ai / exporter / manager
```python
# app/ai.py
def analyze_company_heuristic(place: dict, lang: str = "zh-CN") -> dict
async def analyze_company(place: dict, settings: dict, lang: str = "zh-CN") -> dict   # 内网免密预设或有 api_key 用 LLM，失败回退 heuristic
# lang 以 "en" 开头走英文提示词/英文本地规则，否则中文；默认参数保持旧行为
async def test_llm(settings: dict) -> tuple[bool, str]
# app/exporter.py
export_csv(results: list[dict]) -> bytes      # utf-8-sig
export_xlsx(results: list[dict]) -> bytes
export_json(results: list[dict]) -> bytes
# app/manager.py
class TaskCancelled(Exception): ...
class TaskManager:  # start()/stop()/submit(task_id)/cancel(task_id)
```
导出列（CSV/XLSX 中文表头，顺序固定）：公司名称、行业、Google Maps 类目、公司介绍、公司定位、AI 可解决的问题、电话、邮箱、网址、Facebook、Instagram、LinkedIn、X (Twitter)、TikTok、YouTube、地址、评分、评论数、价格区间、营业时间、纬度、经度、Plus Code、Google Maps 链接、来源搜索词、数据来源、分析方式、抓取时间。
- 数据来源：demo → `演示数据（虚构示例）`；live → `Google Maps`。
- 邮箱多个用 `; ` 连接；`AI 可解决的问题` 用 `1. ...\n2. ...`；营业时间 `Monday: ...; ...`。
- 防公式注入：CSV/XLSX 中以 `= + - @` 开头的单元格需转义或强制文本（纯电话号码模式 `^\+\d[\d\s\-().]{5,}$` 可保留原样）；XLSX 普通字符串不能被当作公式。

### API（backend 实现，frontend 对齐）
```
GET  /                                  -> app/static/index.html
GET  /api/health                        -> {app, version, google_reachable, google_proxy_reachable, llm_configured, llm_model, llm_engine_label}
GET  /api/settings                      -> {base_url, model, api_key_masked, configured, engine_label, ui_language}
PUT  /api/settings   SettingsUpdate     -> 同上（同一服务 api_key 留空=保持原值；clear_key=true 清空；内网免密预设不保留旧密钥；ui_language 缺省=保持原值）
POST /api/settings/test                 -> {ok, message, latency_ms}
GET  /api/tasks                         -> {tasks: [Task]}
POST /api/tasks      TaskCreate         -> Task（201）
GET  /api/tasks/{id}                    -> Task
POST /api/tasks/{id}/cancel             -> Task
DELETE /api/tasks/{id}                  -> {ok: true}（queued/running 返回 409）
GET  /api/tasks/{id}/logs?limit=300     -> {logs: [{id, ts, level, message}]}
GET  /api/tasks/{id}/results?q=&limit=50&offset=0 -> {items: [Result], total, limit, offset}
GET  /api/tasks/{id}/export?format=csv|xlsx|json  -> 附件下载（无结果 400，任务不存在 404）
GET  /api/tasks/{id}/mail               -> {items: Candidate[]}
POST /api/tasks/{id}/mail               -> {items: Mail[]} （按 result_ids 批量生成）
POST /api/tasks/{id}/mail/{result_id}   -> Mail（version + action，改稿重新审核）
GET  /api/mail/library                  -> {items: 已批准的优选话术[]}
GET  /api/mail/accounts                 -> {items: 发件邮箱账号[]}（不含密码，仅 password_masked/has_password）
PUT  /api/mail/accounts                 -> {items: 发件邮箱账号[]}（整体保存；password 留空=沿用已保存密码）
POST /api/mail/accounts/test            -> {ok, message, latency_ms, diagnosis?, advice?}（测试 SMTP 连接与认证，不发信、不落盘；失败时自动诊断同主机常用端口/协议）
POST /api/tasks/{id}/mail/{result_id}/send -> Mail（version + account_id，用所选账号作发件人发送；响应附带 send_log 会话记录）
```
Task：`id, title, mode("demo"|"live"), status("queued"|"running"|"completed"|"failed"|"cancelled"), progress(0-100), message, error, params, total_queries, done_queries, places_found, enriched_count, ai_done_count, results_count, email_count, created_at, started_at, finished_at`。`params` 中代理密码用 `mask_proxy` 打码。
Result：results 字段（emails/ai_opportunities 为 list，hours/extra 为 dict）+ `id, task_id`。
结果分页每条 `extra.outreach` 提供 `solution`（中文方案）、`pitch`（中文销售话术）、`subject` 和 `body`（英文邮件主题和正文，含方案和邀约）、`source`（本地规则或 AI 大模型）。新分析复用现有模型调用；历史、演示或模型缺失时本地补齐，不覆盖既有 extra。邮件草稿须经当前版本审核后方可打开默认邮箱，打开不等于发出；禁止演示外发。预评分和人工登记的真实反馈分开，模拟案例须标注。详情见 docs/plans/2026-12-21-mail-task.md。
发件邮箱账号（发件人选择）：账号字段 `id, name, email, auth("password"|"oauth"), protocol("smtp"=STARTTLS|"smtps"=隐式 SSL|"smtp_plain"=明文), host, port, username, password, is_default`，最多 20 个，只保存在本机 `data/mail_accounts.json`，接口只返回打码密码。首页「设置」里可新增/编辑/删除账号并「测试连接」（只连 SMTP 与认证，不发信、不落盘）。测试失败时后端会在同一主机并行试 465/SMTPS、587/STARTTLS、25/明文三组握手（不登录、不发信），返回 `diagnosis.results`（每组通/不通）与 `advice`（建议组合），前端展示清单并提供「套用建议组合」。Mail Task 审核区从已配置账号列表中选择发件人，「发送邮件」把该账号作为 From 直接发出：仅限当前版本已批准、未改动、非演示的企业；发送成功写入新版本（`sent_from`、`sent_at`、`feedback="sent"`），版本过期返回 409，发送失败返回 502 且不落版本。发送仍不等于客户回复，反馈需人工登记。
SMTP 认证：固定只用一种机制（优先 PLAIN，其次 LOGIN），不用 `smtplib.login()`——它在失败后会继续尝试服务器公布的每种机制，Gmail 会在第一次 AUTH 被拒后直接断线，把真实的 535 掩盖成 "Connection unexpectedly closed"。断线时用服务器最后一条回应还原成认证错误。
发送日志：每次发送（手动与自动发）都写任务日志——"发送邮件：收件人 ← 发件人（版本 vN）"、"发送成功/失败：…"、以及"SMTP 会话：…"（协议命令与服务器回应，`AUTH` 载荷打码、邮件正文不记录）。失败时同一段会话也随 502 的 detail 返回，前端直接显示在邮件工作台顶部。
新安装默认设置：base_url `http://10.210.33.99:8000/v1`，model `deepseek-v4.1-flash`。仅该内网预设免密直连，不发送 Authorization，configured=true；其他预设无 Key 时用本地规则。保留旧显式配置，避免跨服务传递密钥。API Key 只保存在 `data/settings.json`，响应中打码。离线测试须模拟内网模型或显式选择本地规则。
导入任务：`queries` 优先；否则 `keywords × locations` 组合为 `"{kw} in {loc}"`；无 locations 时直接用 keywords；无有效查询返回 400。
任务语言：`TaskCreate.lang`（`""`=跟随全局界面语言，`"zh-CN"`/`"en-US"`）落到 `params.lang`，只决定该任务 AI 分析结论（industry/description/positioning/ai_opportunities）的语言；邮件方案/话术与规则预评仍是中文，不要按 lang 改它们的取值。
多语种：`app/static/i18n.js` 提供 `I18N.t(key, vars)`；HTML 静态文案用 `data-i18n="键"`（元素不能带子节点，否则会被清空）与 `data-i18n-attr="placeholder:键"`；JS 里用 `tr('键')`。文案一律进 `app/static/locales/{语言}.*.js`，zh-CN 与 en-US 的键集合必须一致、不得有重复键。
默认 live，空库启动不生成任务，首页优先展示真实任务；历史演示保留，但不自动打开。仅用户显式选择“运行离线演示”或提交 demo=true 时运行 demo，忽略输入，固定 12 家演示企业，模拟 5–10 秒进度。真实采集失败不得用演示数据填充。
live 流程：搜索 → 逐条详情 → 入库去重 → 官网富化 → AI 分析；单关键词失败重试并继续；全部无结果则 failed 且提示网络/代理/限流原因。`/api/health` 并行短超时检测 Google Maps 页面，`google_reachable` 表示直连，`google_proxy_reachable` 仅表示通过后端本机 http://127.0.0.1:7890 的可达性，缓存约 60 秒。不检测任意用户代理，检测结果不阻止任务。

## 6. 常用命令
```powershell
python -m compileall app run.py scripts
python run.py                 # http://127.0.0.1:8000
python -m pytest -q           # 如未安装 pytest 可用 unittest
```
测试请用临时数据目录（环境变量 `MAPS_DATA_DIR`），不要污染 `data/app.db`。

## 7. 协作约定
- 中文沟通；代码标识符英文，注释简洁。
- 接到任务先读本文件和相关已有文件；只改自己负责的文件。
- 子 agent 完成后回报：改了什么文件、验证命令与结果、遗留问题/风险、需要 lead 或其他人跟进的事项。证据先于结论。
- 发现契约需要变更时先说明原因和影响，由 lead 拍板并同步更新本文件。
