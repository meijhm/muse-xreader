# Changelog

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
