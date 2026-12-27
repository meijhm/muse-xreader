# Changelog

## v1.1.1 — 2026-12-27

文档补齐（无代码逻辑变更，仅版本号同步）：README 首行明示个人学习
项目/按现状提供/不承诺维护；免责段明文反规避红线（只读不登录，禁止
反机器人/验证码/DRM/付费墙绕过、TLS 指纹伪造、代理轮换、复用第三方
cookie）且免责不解除遵守目标站条款的责任；明示访客通道依赖 X 未公开
内部端点、可能随时失效、失效如实报错/降级标注；许可证段一句说清代码
MIT 授权、定位学习研究。英文摘要同步。

## v1.1.0 — 2026-12-27

安全修复 + 体验改进（多模型审查后落地）。

- **安全**：curl 通道重定向后复查最终 URL（主机白名单/https/443 端口）、
  `--max-redirs 5`；守卫拒绝（XReaderError）不再被当瞬时故障重试或落
  curl 回退；header 含 CR/LF/NUL 直接拒绝（防 curl 配置注入）；curl 响应
  实际字节数复查大小封顶（chunked 绕不过）；出站 URL 只许 443/无端口；
  urllib 重定向拒绝 https→http 降级与非白名单落点
- **修复**：media 下载封顶真正生效 50MB（此前被通用 8MB 响应封顶截断）；
  `media <handle>` 不再双倍拉时间线；`--count` 必须为正整数、`--delay`
  必须 ≥0；search 零结果返回 ok + 空列表（不再报错）
- **timeline 分页**：访客 GraphQL cursor 分页（最多 10 页、去重、partial
  标注）；上游访客封顶约 5 条时自动 FxEmbed 补齐并标注通道
- **--compact**：子命令前后都可；文本每帖一行，JSON 剥离空字段
- **结构化错误码**：JSON `error={code,message}`（invalid_input /
  channel_down / rate_limited / not_found / upstream_error / internal），
  文本模式 `error [code]: message`，退出码仍为 1
- 离线测试增至 32 个
- 注：syndication（cdn.syndication.twimg.com）回退腿实测从本机出口
  一律 403，未能验证，未上线（不发死代码）

## v1.0.0 — 2026-12-27

首个公开版本。单文件 Python stdlib-only CLI（`scripts/xreader.py`）+
Muse 技能包形态（`SKILL.md`），十一条命令全部支持 `--json` 统一信封。

- **read / comments / thread / user / media**：FxEmbed v2 → v1 回退链；
  全文、互动数、媒体、外链（敏感参数剥离）
- **timeline**：访客 GraphQL `UserOriginalsTimeline` 主通道——纯本人
  原创帖、过滤回复（guest token 缓存 1 小时、401/403/429 自动续；
  queryId 每日解析 + 硬编码兜底）；FxEmbed statuses 垫后回退并标注
- **search**：五腿并行合并去重（Nitter RSS / Tavily 免 Key / You.com
  免费 MCP / Exa MCP / DuckDuckGo html），逐条标注来源腿，腿失败如实
  报告；精确短语优先、其次新近
- **trends**：trends24.in → getdaytrends.com，状态文件快照算 ▲▼NEW
- **hot**：newsnow 六平台热榜（微博/知乎/B站/抖音/头条/百度）
- **batch**：批量读帖，逐条失败隔离，上限 100 条
- **status**：并行探针通道健康矩阵，DOWN 如实报原因
- **安全**：输入严解析、出站主机白名单（SSRF 守卫）、敏感参数剥离
  （含分号走私）、XML DOCTYPE 拒绝、响应 8MB / 媒体 50MB 封顶、
  Key 只走环境变量且不进 argv、状态文件原子写 0600、无 eval/exec/shell
- **传输**：urllib 优先且尊重代理环境变量，curl 可选回退（某些代理
  出口下 urllib 被断连而 curl 正常）
- 离线单元测试 17 个（`python3 -m unittest discover -s tests`）
