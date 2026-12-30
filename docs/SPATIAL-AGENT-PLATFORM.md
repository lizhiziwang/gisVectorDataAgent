# 空间智能体平台设计

> 目标：把「一个对话 + 一个规则/大模型规划器」的空间分析助手，升级成
> **可配置、可编排、可治理的空间智能体服务平台**。
>
> 交互仍然是桌面端自然语言对话；底层把意图理解、逻辑推理、任务规划、决策执行
> 拆成「智能体模式 → 技能/知识 → 工具」三层，再用统一的平台配置把它们装配起来。
>
> 参考 opencode 的 session / tool-loop / permission / agent-definition 思路，
> 但保留本项目纯 Qt、无 WebView、无独立 Web 服务的桌面形态。

---

## 1. 总体结构

```text
┌────────────────────────────────────────────────────────────────────┐
│ 交互层  native/chat.py · native/app.py · native/platform_page.py   │
│   对话 / 轨迹 / 计划卡 / 自动模式标识 / 平台管理页                  │
└───────────────────────────────┬────────────────────────────────────┘
                                │ 同进程信号 / 事件
┌───────────────────────────────▼────────────────────────────────────┐
│ 智能体层  app/agent_platform/agents.py                             │
│   router.py 按复杂度自动选模式；用户无需手动切换                    │
│   工作流 workflow · 长规划 long_plan · 循环推理 loop                │
│   统一输出 {reply, steps, lines, layers, milestones, clarify}       │
└───────────────┬───────────────────────────────┬────────────────────┘
                │                               │
┌───────────────▼─────────────┐   ┌─────────────▼────────────────────┐
│ 技能 / 知识层               │   │ 工具层                           │
│ skills/gis|business|third  │   │ builtin GIS + system + MCP       │
│ knowledge.py SQLite/sqlite-vec │   │ tools.py 统一 schema / 执行       │
└───────────────┬─────────────┘   └─────────────┬────────────────────┘
                │                               │
┌───────────────▼───────────────────────────────▼────────────────────┐
│ 配置 / 治理层  service.py · store.py · security.py · mcp.py        │
│   模型 · 智能体 · 知识库 · MCP · 技能 · 远控 · 监控 · 安全审计      │
└────────────────────────────────────────────────────────────────────┘
```

设计约束：

- `app/` 不 import Qt；平台层可在 CLI / 测试 / 未来远程服务里复用。
- 对话只依赖 `Platform.run(...)` 的返回结构，不关心模式实现。
- 工具执行沿用 `app/agent.py::run_plan` 的校验、建层、撤销约定，不另造一套 GIS 算子。
- 不引入 Web 服务；MCP 是**出站**连接，不是把应用变成服务器。

---

## 2. 从 opencode 借什么、不借什么

| opencode 概念 | 本项目映射 | 说明 |
|---|---|---|
| Server + TUI/IDE 客户端 | 进程内 `AgentRuntime` + Qt 信号 | 不照搬 HTTP；保留运行时与 UI 解耦 |
| Session / Message / Parts | `app/storage.py` 的 session/message/part | 已有 SQLite WAL；新增运行记录 JSONL |
| Tool loop | `loop` 模式：思考 → 工具 → 观察 | 模型每轮输出一个 JSON 动作 |
| Permission allow/ask/deny | `security.py` 通配符策略 + 确认通道 | 按智能体覆盖，再按平台策略 |
| Agent 定义（markdown frontmatter） | `agents` 配置（模式/模型/技能/工具/步数） | 管理页可视化编辑 |
| Skill / instruction | 分层技能卡（Markdown） | GIS 通用 / 业务场景 / 第三方 |
| MCP | `mcp.py` JSON-RPC 客户端 | GeoServer / QGIS / 自定义服务器 |
| Subagent / fork | 长规划里的「里程碑」+ 每次独立 `run_agent` | 暂不做完整父子 session，先复用步骤记录 |

**不借**：HTTP server、SSE 总线、TUI 渲染、代码编辑工具。桌面端用 Qt 事件循环和
`TaskScheduler` 已经能表达排队、取消、事件流。

---

## 3. 三种智能体模式

模式由 `app/agent_platform/agents.py::PlatformAgentRunner` 实现，每个模式对应一个
`AgentProfile`（可在「设置 → 平台 → 智能体」改模型/技能/工具/步数）。**聊天里不再
让用户手动选模式**：每次发送前由 `router.py::choose_mode` 按任务复杂度自动路由，
底部只显示「自动 · 本轮：长规划」和选择理由。

### 3.0 自动路由

- 简单单步 / 边界清晰 → `workflow`；
- 多阶段、批量、报告、明确先后步骤 → `long_plan`；
- 开放式排查、数据体检、需要边看结果边调整 → `loop`；
- 澄清回答和「继续 / 接着 / 再」这类短句沿用上一轮模式，避免任务中途跳形态。
- 路由不额外请求模型，理由随 `res["mode_reason"]` 返回并显示在轨迹里。

### 3.1 工作流 `workflow`

- 适用：目标清楚、步骤可预先确定，例如「缓冲区 → 裁剪 → 按类型统计」。
- 行为：复用 `run_agent` 的「规划 → 执行 → 观察 → 修复」闭环；一次规划、按序执行。
- 事件：`plan`（计划卡）→ `step`（逐行状态）→ 完成回复。
- 为什么先复用它：确认弹窗、撤销登记、算子校验、澄清、算子生成都已成熟；
  后续把线性计划编译成 DAG 时，执行语义和 UI 不需要改。

### 3.2 长规划 `long_plan`

- 适用：多阶段项目，例如「先做数据体检，再做风险筛选，最后出选址建议」。
- 流程：
  1. 模型拆 `2~6` 个里程碑：`title / objective / done_when`；
  2. 每个里程碑调用一次工作流，独立规划、执行；
  3. 里程碑失败时，模型只重规划剩余部分（最多一次）；
  4. 汇总「完成了几个里程碑 + 每段结果 + 失败原因」。
- 事件：`plan`（里程碑计划卡）→ `milestone`（运行/完成/失败/重规划）→ 最终回复。
- 没有模型时按分句降级，并明确告诉用户「已按分句降级」，不假装是模型规划。

### 3.3 循环推理 `loop`

- 适用：需要探索、边做边看的任务，例如「先看看有哪些图层和字段，再决定怎么算」。
- 模型每轮只输出一个 JSON：
  ```json
  {"action":"tool","tool":"sys.layer_describe","args":{"layer":"地块"},"thought":"先确认字段"}
  {"action":"final","reply":"..."}
  {"action":"clarify","question":"...","options":["..."]}
  ```
- 执行工具后，把有界的观察结果追加到下一轮；达到 `max_steps` 或模型给 `final` 停止。
- 工具来自统一工具层：内置算子、`sys.*` 系统工具、`mcp.<server>.<tool>`。
- 安全：执行前按智能体/平台策略判定 `allow / ask / deny`；没有确认通道时，`ask` 按拒绝处理。
- 没有模型时回退到规则工作流，并在 `note` 里说明，不把「离线兜底」当成循环推理成功。

---

## 4. 技能层

目录即数据源，不引入数据库：

```text
skills/
├── postgis.md                    # 旧技能：根目录，按 GIS 通用处理
├── business/
│   ├── emergency-shelter/SKILL.md
│   ├── urban-renewal/SKILL.md
│   └── market-coverage/SKILL.md
└── third_party/
    ├── geoserver/SKILL.md
    └── qgis/SKILL.md
```

- 解析：`app/agent_platform/skill_catalog.py`，递归扫描 `SKILL.md` / `*.md`；
  frontmatter 的 `category` 优先，否则按一级目录归类。
- 召回：查询词与技能名/描述/正文做中文 n-gram + 关键词打分，取前 4 段、总长 ≤ 4200 字。
- 注入：
  - 工作流：追加到 `memory_context`，旧 Planner 也能看到；
  - 长规划：里程碑提示词 + 每个里程碑的子运行；
  - 循环推理：系统提示词。
- 启停：平台页勾选写 `skill_overrides`；旧 `settings.json` 的 `skills_disabled` 继续兼容。
- 扩展：新增一个目录 + `SKILL.md` 即可，不需要改代码；第三方技能写清工具名、参数、失败处理。

### 4.1 知识库：SQLite + sqlite-vec

- 文档仍由「平台 → 知识库」编辑，权威副本在 `data/platform.json`；启动/保存时同步到
  `data/knowledge.db`，DB 丢了可以从配置重建。
- `knowledge.py` 把正文切成约 560 字的块，块间留 80 字重叠；每块写 `kb_chunks`
  （正文 + float32 向量），有扩展时同时写 `kb_vec` 的 `vec0` 虚表。
- 装了 `sqlite-vec` 时用 `vec0` 的 kNN；没装时同一份 SQLite 分块用 NumPy/Python
  余弦兜底，管理页会明确显示「sqlite-vec」还是「NumPy 兜底」，不假装已经启用。
- 默认 embedding 是**离线稳定哈希**（中文 2~4 字 n-gram、英文词，384 维），不联网；
  `GIS_AGENT_KB_DIM` 可改维度，改维度会重建索引。
- 加载顺序：`GIS_AGENT_SQLITE_VEC` 指定的扩展 → 已安装的 `sqlite_vec` 包 →
  `vendor/sqlite_vec`（随仓库带的 Windows x64 包）。非 Windows / 非 x64 环境会自动
  退回 SQLite + NumPy，仍可检索。
- 排序是混合的：向量相似度 0.72 + 词法重合 0.28；`sys.knowledge_search`、长规划、
  循环推理都走同一个 `KnowledgeIndex.search()`，上下文仍截断到预算。
- 若 `data/` 不可写，DB 初始化失败会自动退回词法检索，不阻塞聊天。

---

## 5. 元数据层

- `DatasetMeta` 补的是**业务元数据**：名称、类型、对应图层 id、CRS、来源、责任人、
  标签、说明、更新时间；技术元信息（字段、要素数）仍由图层自身提供。
- 管理页可增删改查；`sys.layer_list` / `sys.layer_describe` 会带上业务说明，
  循环推理在选图层时能看到「这份数据是什么」。
- 运行成功生成新图层后，平台自动登记一条（`source=工作流运行生成` / `长规划` /
  `循环推理`），已存在的图层 id 不重复登记。
- 元数据不替代知识库：知识库放规范、口径、接入说明；元数据放「这一份数据」的标签和责任人。

---

## 6. 工具层

### 5.1 三类工具

| 类型 | 命名 | 来源 | 执行 |
|---|---|---|---|
| 内置 GIS | `buffer` / `clip` / `area_stats` … | `app/tool_registry.py` | `run_plan`（同一套校验/建层） |
| 系统 | `sys.layer_list` / `sys.layer_describe` / `sys.knowledge_search` | `tools.py` | 直接读 Store / KnowledgeIndex |
| MCP | `mcp.<server_id>.<tool>` | `mcp.py` | JSON-RPC `tools/call` |

统一描述 `ToolDescriptor` 提供 `name / title / description / schema / read_only / kind`；
循环推理只拿到截断后的 schema（最多 24 个参数、描述 180 字），避免提示词爆炸。

### 5.2 MCP 接入

`mcp.py` 自己实现最小 JSON-RPC 客户端，不依赖官方 `mcp` 包：

```text
initialize → notifications/initialized → tools/list → tools/call
```

- `http`：POST JSON-RPC，支持 `mcp-session-id` 和 `text/event-stream` 响应。
- `stdio`：启动本地命令，按行收发；读线程 + 队列实现超时，不阻塞 UI。
- 管理页「测试连接」才建立连接并缓存 `tools`；平时只读配置。
- 种子（默认停用、可改）：
  - **GeoServer MCP**：`http://127.0.0.1:8080/geoserver/mcp`
  - **QGIS MCP**：`qgis-mcp`（stdio）
- 注意：不同发行版的 MCP 端点/启动命令不同，这里给的是可编辑模板，不假设服务已安装。

### 5.3 权限与审计

- `security.py` 匹配顺序：智能体 `permissions` → 平台 `tool_policies` → 默认策略。
- 支持 `fnmatch` 通配符：`mcp.*`、`export_*`、`*`。
- 写类工具（导出/发布/裁剪/缓冲等）即使默认 `allow`，在 `confirm_write=true` 时也至少问一次。
- `audit.jsonl` 记录运行、工具调用、状态、耗时；`api_key/token/password/authorization`
  自动替换为 `***`，参数摘要截断。

---

## 7. 配置与管理层

统一入口：**Agent 设置 → 平台**（不新增顶栏按钮，保持标题栏安静）。
左侧 10 个模块：

| 模块 | 能做什么 | 持久化 |
|---|---|---|
| 概览 | 智能体/模型/知识库/元数据/工具/技能/MCP/通道计数，三种模式说明 | 只读 |
| 智能体 | 新建/编辑/删除；模式、模型、技能、工具、最大步数、权限 JSON、启用 | `agents` |
| AI 模型 | 多模型配置；格式、Base URL、Key、模型名、温度、token；应用到对话模型 | `models` |
| 知识库 | 新建/删除知识库；添加/删除/预览文档；sqlite-vec 向量检索 + 索引状态 | `knowledge_bases` / `data/knowledge.db` |
| 元数据 | 图层/数据集的业务含义、来源、责任人、标签；CRS 与图层 id | `metadata` |
| 工具与 MCP | MCP 服务器增删改、测试连接、工具缓存；全部工具清单筛选 | `mcp_servers` |
| 技能 | 按三类展示、勾选启停、打开目录、重新注入 | `skill_overrides` |
| 远控通道 | webhook / websocket / 远程 MCP 的端点、Token、事件订阅 | `remote_channels` |
| 运行监控 | 运行记录（模式/智能体/状态/步数/耗时）+ 审计日志 | `runs.jsonl` / `audit.jsonl` |
| 安全 | 默认策略、最大步数、审计、写确认、允许写入目录、工具策略 JSON | `security` |

存储：`data/platform.json`（原子写：临时文件 + replace）。`data/` 不可写时只在本次
会话生效，界面提示，不影响打开设置或聊天。

### 7.1 远控通道

- 运行开始/结束会向**已启用**的 `webhook` 通道推送 `run.started` / `run.finished`，
  后台队列发送，不阻塞 Agent；失败只记在通道错误里。
- Token 不进请求体，用 HMAC-SHA256 放在 `X-GIS-Agent-Signature`；
  消息只带模式、状态、步数、回复摘要，不带图层数据。
- `websocket` / `mcp_remote` 目前只保存配置，等明确对端协议后再接；
  管理页的「发送测试」只测试 webhook，不会假装测试成功。
- 平台只做**出站**，不会因为配置了通道就监听外部指令；远程执行/审批要另建服务端。

---

## 8. 对话接线

- `native/chat.py` 底部是自动模式标识：不再手动选，运行时显示本轮实际形态。
- `on_send` 固定把 `"auto"` 交给 `Platform.run`；`Platform.route_mode` 根据任务文本
  和历史/澄清上下文选实际模式；`workflow` 与旧行为完全一致，`long_plan/loop` 走新运行时。
- 上下文接线（修复答非所问）：
  - `app/chat_context.py::clean_history` 统一 `content/count` 字段，去掉旧的追加澄清块，
    折叠连续重复，避免模型只收到空历史或指数级嵌套消息；
  - 用户在输入框直接回答澄清时，也记录 `{origin, question, answer}`；之前只有点选项
    才记录，短回答会被模型当成新任务；
  - 每次请求把会话摘要 + 记忆上下文一起注入，不再只靠 `MemoryManager.context` 召回；
  - 澄清只拼一次「原始需求 + 当前问题 + 回答」，`origin` 始终保留最初任务。
- `@图层` 提及会去掉 `@`、保留图层名；如果图层名叫「新建图层」，句首就会像
  “新建图层”命令。意图解析现在会先用已知图层名做前缀剥离，再判断创建/编辑，
  避免把图层名里的动词当成动作。
- 事件：
  - `mode`：状态与轨迹显示当前智能体、自动选择理由；
  - `plan`：计划卡；长规划用「里程碑计划」，步骤事件不覆盖里程碑行；
  - `milestone`：更新里程碑卡 + 轨迹；
  - `thought`：轨迹显示「思考」；
  - `tool`：工具调用/完成/拒绝；
  - `run_finished`：运行记录结束。
- 失败回退：自动模式异常时退回 `run_agent`，并在 `note` 里保留错误，
  避免用户以为新模式静默成功。

---

## 9. 关键文件

```text
app/agent_platform/
├── __init__.py          # Platform 门面
├── models.py            # Agent/Model/MCP/Knowledge/DatasetMeta/Remote/Security/RunRecord
├── store.py             # platform.json + runs.jsonl + 默认种子
├── skill_catalog.py     # 分层技能扫描 / 召回
├── knowledge.py         # SQLite 分块 + sqlite-vec/NumPy 向量检索
├── mcp.py               # HTTP / stdio MCP 客户端
├── tools.py             # 统一工具目录 + 执行
├── security.py          # allow/ask/deny + 路径 + 审计
├── remote.py            # webhook 出站事件 + HMAC 签名（后台队列）
├── router.py            # 按任务复杂度自动选工作模式
├── agents.py            # 三种模式运行时
└── service.py           # Platform 门面实现

app/chat_context.py       # 历史字段统一 / 去澄清拼接 / 连续重复折叠

native/platform_page.py  # 平台管理页（10 个模块）
native/chat.py           # 自动模式标识 + 事件渲染
native/app.py            # 平台初始化 / on_send / 事件分发
skills/business/*        # 业务场景技能
skills/third_party/*     # 第三方技能
tools/test_platform.py   # 回归
tools/test_empty_layer.py # 空图层骨架回归
tools/test_draw_square.py # 画正方形 / 意图区分回归
tools/test_draw_shape.py  # 三角形/矩形/圆形 / @图层提及回归
tools/test_nl_routing.py  # 自然语言路由 / 误建空图层守卫回归
tools/test_rename_layer.py # 原地重命名 / 保留 id 与要素回归
tools/test_auto_toolgen.py # 能力缺口自动生成工具 / 询问保存回归
tools/test_tool_repair.py # 自定义工具报错后自动修代码并重试回归
tools/test_mode_router.py # 自动路由 / 上下文清理回归
```

---

## 10. 验证

```bash
.venv\Scripts\python.exe tools\test_empty_layer.py
.venv\Scripts\python.exe tools\test_draw_square.py
.venv\Scripts\python.exe tools\test_draw_shape.py
.venv\Scripts\python.exe tools\test_nl_routing.py
.venv\Scripts\python.exe tools\test_rename_layer.py
.venv\Scripts\python.exe tools\test_auto_toolgen.py
.venv\Scripts\python.exe tools\test_tool_repair.py
.venv\Scripts\python.exe tools\test_mode_router.py
.venv\Scripts\python.exe tools\test_platform.py
```

`test_empty_layer.py` 覆盖无源数据的空面/线/点图层、CRS、初始字段和计划执行；
`test_draw_square.py` 覆盖「新建空图层」与「在已有空图层上画正方形」的意图区分；
`test_draw_shape.py` 覆盖 `@图层` 提及、三角形/矩形/圆形和规则图形直接写入目标图层；
`test_nl_routing.py` 覆盖创建/绘制/投影/编辑的自然语言路由，以及「已有图层编辑请求只返回 create_layer」时拒绝执行空图层；
`test_rename_layer.py` 覆盖原地重命名保留 id/要素/坐标系，以及复制/格式转换不能冒充重命名；
`test_auto_toolgen.py` 覆盖模型引用未知算子或明确说没有工具时自动生成工具请求，缺字段/缺数据不会误触发；
`test_tool_repair.py` 覆盖自定义工具执行报错后自动修复代码、只重试失败步骤并最终成功，生成代码没过安全检查/试跑失败时自动回灌重写，以及沙箱异常类和被裁几何列兜底；
`test_mode_router.py` 覆盖复杂度路由、澄清承接、history 字段兼容和去重；
`test_platform.py` 覆盖：默认配置、技能三层、知识检索、SQLite 向量索引/重建、Fake MCP、
工具目录、权限、元数据、webhook 出站签名、三种模式、自动模式路由、配置持久化、
运行/审计记录、平台页、设置页、主窗口接线。

MCP 的 FakeTransport 不启动子进程、不联网；真实 GeoServer/QGIS 连接需在目标环境
配置好端点和命令后，用「工具与 MCP → 测试连接」验证。

---

## 11. 后续扩展

1. **工作流 DAG**：把 `workflow` 的计划编译成 `app/flow.py` 的 DAG，复用现有流程编辑器；
   执行仍走 `run_plan`/`OPERATIONS`，确认与撤销语义不变。当前工作流仍复用
   `run_agent`，`tool_ids` 只在循环推理模式严格生效；下一步给 `run_agent` 加 allowlist，
   或在 DAG 编译后再执行。
2. **父子会话**：长规划的里程碑落成子 run，支持真正的 fork / 回退 / 摘要。
3. **真实 embedding**：SQLite/sqlite-vec 索引已就位；当前用离线哈希向量，下一步接
   BGE/OpenAI 等 embedding 模型，保留同一个 `KnowledgeIndex` 接口。
4. **远程审批**：webhook 出站已具备；下一步接远程审批回传与 websocket / 远程 MCP 协议。
5. **MCP 工具缓存治理**：按服务器记录 schema 版本、失败率、平均耗时，管理页展示。
6. **权限模板**：为「只读分析 / 发布运维 / 第三方探索」提供预设，而不是手写 JSON。
