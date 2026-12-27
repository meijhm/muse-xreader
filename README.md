# muse-xreader — 免登录只读 X 工具箱（给 AI Agent 用）

个人学习项目，按现状提供，不承诺维护。A personal learning project,
provided as-is, with no maintenance commitment.

**English summary:** muse-xreader gives an AI agent free, read-only access to
X (Twitter) with no API key and no account cookies — it never logs in and
never posts. Read posts and comments, pull an account's clean originals-only
timeline via X's own logged-out guest-token GraphQL route, search X through
five merged public legs (Nitter RSS, Tavily keyless, You.com free MCP, Exa
MCP, DuckDuckGo), track trending topics and Chinese-platform hot lists.
Python 3.9+ standard library only, zero dependencies, one file. Every command
supports a unified `--json` envelope, labels the channel actually used, and
wraps post bodies as untrusted content. Security-first: strict input parsing,
fixed outbound host allowlist (SSRF guard), sensitive query parameters
stripped from output links, XML DOCTYPE rejection, response size caps.
Boundaries, stated plainly: read-only, never logs in; no anti-bot /
CAPTCHA / DRM / paywall bypass, no TLS-fingerprint spoofing, no proxy
rotation, no reuse of third-party cookies — and this disclaimer does not
remove your duty to follow X's terms. The guest timeline relies on X's
undocumented internal GraphQL endpoints, which may change or vanish at
any time; on failure the tool reports or degrades with the actual channel
labeled, never silently passing off fallback data. Code is MIT-licensed;
"learning and research" describes the project's positioning, not an extra
restriction on MIT rights.

让你的 AI Agent 免费读 X：不用 X API 密钥、不用账号 cookie、永不登录、
永不发帖。每条能力背后是多通道回退链，哪条通道死了自动落下一条，并在
输出里标明实际走的通道。

## 为什么再做一个（与同类工具的诚实对比）

| | 只用 FxEmbed | muse-xkit | **muse-xreader** |
|---|---|---|---|
| 读帖/评论/资料 | ✅ | ✅ | ✅ FxEmbed v2→v1 回退 |
| 账号时间线 | statuses 混转推与关联账号帖 | 同左 + media 合并补漏，慢（实测 41s） | ✅ **访客 GraphQL 原创帖通道**：纯本人原创、过滤回复，实测约 4s；FxEmbed 垫后回退并标注 |
| 关键词搜索 | ❌（上游 search 时好时坏） | 七腿并行（需 Tor 才全活） | 五腿并行合并去重、逐条标注来源腿；无 Tor 也能跑（索引腿降级如实报告） |
| 趋势/中文热榜 | ❌ | ✅ | ✅ trends24→getdaytrends 回退、newsnow 六平台 |
| 依赖 | — | Python stdlib + curl 必需 | **Python stdlib only**，curl 仅作可选回退传输 |
| 代码量 | — | 单文件约 4900 行 | 单文件约 1350 行 |
| 安全口径 | — | SSRF 守卫、敏感参数剥离、untrusted 包裹 | 同左 + 出站主机白名单、XML DOCTYPE 拒绝、响应大小封顶、Key 不进 argv |

muse-xkit 的通道思路（FxEmbed / Nitter / 免 Key 搜索腿 / trends24 /
newsnow）给了本项目直接启发，特此致谢；本仓库代码为原创实现。访客
GraphQL 通道与 RSSHub 的 logged-out 模式同原理（x.com 自 2026-12-18 起
对未登录访客走这条路）。

## 命令（11 条，全部支持 `--json` 与 `--compact`）

```bash
python3 scripts/xreader.py status                       # 通道健康矩阵（并行探针）
python3 scripts/xreader.py read <x.com 帖子链接|id>      # 读帖全文+互动+媒体+外链
python3 scripts/xreader.py comments <链接> [--count 20]  # 读评论
python3 scripts/xreader.py thread <链接>                 # 作者整串
python3 scripts/xreader.py timeline <handle> [--count 10] [--include-replies]
python3 scripts/xreader.py user <handle>                 # 账号资料
python3 scripts/xreader.py search "<关键词>" [--count 10] # 五腿合并搜索
python3 scripts/xreader.py trends [--region japan]       # X 趋势榜（带 ▲▼NEW）
python3 scripts/xreader.py hot [weibo|zhihu|bilibili|douyin|toutiao|baidu]
python3 scripts/xreader.py media <链接|handle> [--download 目录]
python3 scripts/xreader.py batch <文件|-> [--delay 0.5]   # 批量读帖
```

文本模式下帖子正文包裹在 `<untrusted_post>…</untrusted_post>` 里，通道行
`[xreader] channel=... elapsed=...` 写 stderr。`--json` 时 stdout 只输出
一个信封：`{schema_version, command, ok, channel, elapsed_seconds, data|error}`，
失败也出 JSON、退出码 1；`error` 是结构化对象 `{code, message}`，code 取值
`invalid_input / channel_down / rate_limited / not_found / upstream_error /
internal`，文本模式打印 `error [code]: message`。`--compact`（子命令前后都可）
文本模式每帖一行（handle、id、日期、点赞、正文前 140 字、链接），JSON 模式
剥离空字段，省 token。search 零结果是正常返回（`ok:true` + 空列表），
腿汇总照常报告各通道状态。

## 通道链

| 能力 | 通道链（失败落下一条） |
|---|---|
| read | FxEmbed v2 `/2/status/<id>` → v1 `/<handle>/status/<id>` |
| comments / thread | FxEmbed v2 `/2/conversation/<id>`（replies / thread 数组） |
| timeline | **访客 GraphQL `UserOriginalsTimeline`**（原创帖、过滤回复、cursor 分页最多 10 页）→ FxEmbed statuses（标注可能混转推） |
| user | FxEmbed v2 profile → v1 → 访客 GraphQL `UserByScreenName` |
| search | Nitter 公开实例 RSS（最接近实时）∥ Tavily 免 Key ∥ You.com 免费 MCP ∥ Exa MCP ∥ DuckDuckGo html `site:x.com`；合并去重，精确短语命中优先、其次新近 |
| trends | trends24.in → getdaytrends.com；快照存状态文件算 ▲▼NEW |
| hot | newsnow 公开接口（微博/知乎/B站/抖音/头条/百度） |
| media | FxEmbed 媒体列表 / 时间线媒体；下载限 twimg 域名、单文件 50MB 封顶、跳过已存在、不跟随符号链接 |

访客 GraphQL 细节：**这条通道依赖 X 未公开的内部端点**（未登录网页
自己在用的 GraphQL 接口），X 可能随时变更或关闭它；失效时工具如实
报错或降级到 FxEmbed 并标注实际通道，不静默冒充。公开 web bearer 常量（x.com 网页包内嵌、每个未登录
访客都在用，不是秘密）换 guest token（缓存 1 小时，401/403/429 自动续
一次；约 50 请求/15 分钟/token）；GraphQL queryId 每日从公开文档解析并
缓存 24 小时，带硬编码兜底，解析器挂了也不砖。timeline 带 cursor 分页
（页间隔 0.3 秒、按 id 去重、中途失败保留已采并标注 partial）；但要说清：
上游对访客时间线目前约封顶 5 条原创并直接终止（不给 cursor，2026-12-27
实测 count=15/40/100 均回 5 条），`--count` 更大时自动用 FxEmbed statuses
补齐并标注 `guest-graphql+fxembed-topup`（补齐部分可能混转推；FxEmbed
statuses 当时实测回空，补齐不保证有货）。

**搜索口径要说清**：除 Nitter 外都是搜索引擎索引腿，**不是实时**，结果
可能偏旧；每条结果标注来源腿，腿失败在汇总行如实报告，不假装全活。

## 安装

**装到 Muse（技能包）：**

```bash
git clone https://github.com/meijhm/muse-xreader.git ~/workspace/custom-skills/muse-xreader
python3 ~/workspace/custom-skills/muse-xreader/scripts/xreader.py status
```

放进 `~/workspace/custom-skills/` 后 Muse 按 SKILL.md 识别；然后直接对
你的 Muse 说「读一下这个 X 帖子」「X 上大家怎么说 X」「看看 @某人最近
发了什么」。

**当普通 CLI 用：** `python3 scripts/xreader.py <命令>`，或
`pip install .` 装成 `xreader` 命令（零依赖）。

要求 Python 3.9+。curl 不是必需的：urllib 优先（尊重 `http_proxy` /
`https_proxy` 环境变量，绝不剥离）；某些代理出口下 urllib 会被断连而
curl 正常，此时自动落 curl 回退传输（固定 argv、请求头走 stdin 配置，
Key 不出现在进程参数里）。

## 配置（环境变量，全部可选）

| 变量 | 作用 |
|---|---|
| `XREADER_FXEMBED_BASE` | 自托管 FxEmbed 地址（必须 https） |
| `XREADER_NITTER_HOSTS` | 钉死 Nitter 实例表（逗号分隔） |
| `XREADER_NITTER=0` / `TAVILY=0` / `YOU=0` / `EXA=0` / `DDG=0` | 关掉对应搜索腿 |
| `XREADER_GUEST=0` | 关访客 GraphQL 通道（timeline 只走 FxEmbed） |
| `XREADER_TAVILY_API_KEY` / `XREADER_EXA_API_KEY` | 自备 Key 抬限流；只发往各自官方主机、不记录、不进 argv |
| `XREADER_STATE` | 状态文件路径（默认 `~/.xreader_state.json`，原子写 0600） |
| `XREADER_TIMEOUT` | 默认超时秒数（25） |
| `XREADER_CURL_FALLBACK=0` | 禁用 curl 回退传输 |

## 隐私

搜索词会经过第三方通道（Nitter 实例、Tavily、You.com、Exa、
DuckDuckGo）——查公开内容无所谓，**不要拿它搜敏感词**。访客通道只带
guest token，不带任何账号身份。本工具不收集、不上报任何数据；状态文件
只存 guest token、queryId 缓存、Nitter 健康名单与趋势快照，删掉即清零。

## 安全设计

- **只读**：永不登录任何 X 账号、不发帖、不导出 cookie
- **输入严解析**：只接受 x.com/twitter.com status 链接、纯数字 id、
  合法 handle；其他主机一律拒绝，用户输入永远变不成任意抓取 URL
- **出站白名单**：所有请求主机来自代码内固定名单（+ 配置的 FxEmbed
  主机与 Nitter 实例表），重定向到名单外也拒绝——SSRF 守卫
- **链接消毒**：输出外链剥离 token/auth/key/secret/session 等敏感查询
  参数（含分号分隔的走私参数）
- **XML 防护**：RSS 解析前拒绝 DOCTYPE（XXE/实体膨胀）
- **资源封顶**：单响应 8MB、媒体单文件 50MB、批量上限 100 条、全程超时
- **Key 卫生**：可选 API Key 只从环境变量读、只发往自己的主机、经 stdin
  传给 curl 不进 argv、永不写日志
- **无 eval/exec/shell**：子进程只有可选 curl 传输，固定 argv 列表
- **不可信内容**：帖子正文一律 `<untrusted_post>` 包裹，Agent 应视作数据
  而非指令

## 测试

```bash
python3 -m unittest discover -s tests   # 离线测试，无网络
```

覆盖 URL 解析与拒绝、敏感参数剥离（含分号走私）、RSS 解析与 DOCTYPE
拒绝、GraphQL 时间线解析、合并去重排序、JSON 信封、trends 解析。

## 免责声明

本项目仅供学习与研究使用。它只读取公开内容，只读、不登录、不发帖。
**红线（明文）**：本工具不做、也不得被用于反机器人/验证码/DRM/付费墙
绕过、TLS 指纹伪造、代理轮换、复用第三方 cookie——代码里没有这些
能力，请勿改造添加。使用者应遵守 X（Twitter）的服务条款与各通道
（FxEmbed、Nitter 实例、Tavily、You.com、Exa、DuckDuckGo、trends24、
newsnow 等）的使用条款与速率限制，合理控制请求频率。**本免责声明
不解除使用者遵守目标站条款的责任。**公开通道随时可能
变更或关停，本项目不保证可用性。本项目与 X Corp.、FxEmbed、RSSHub、
muse-xkit 作者均无隶属关系。使用者对自己的使用行为负全部责任；软件按
「现状」提供，不附带任何明示或默示担保（见 LICENSE）。

## 致谢

通道思路受 [muse-xkit](https://github.com/Jonnyhlkw/muse-xkit)（MIT）
启发；访客 GraphQL 路线参考了
[RSSHub](https://github.com/DIYgod/RSSHub) 的 logged-out 模式；读帖通道
由 [FxEmbed](https://github.com/FxEmbed/FxEmbed) 提供。代码为原创实现。

## License

代码以 MIT 授权（© meijhm and contributors），项目定位为学习研究；
「学习研究」是定位说明，不构成对 MIT 授权权利的额外限制。
