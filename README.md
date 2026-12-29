<div align="center">

# DataPilot-Agent

**面向电商数据分析的可控 Text-to-SQL 多智能体框架**

*Controllable Multi-Agent Text-to-SQL Framework for E-Commerce Data Analytics*

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![SQLite](https://img.shields.io/badge/SQLite-Read--Only-003B57?logo=sqlite&logoColor=white)](src/datapilot_agent/resource/sqlite_db.py)
[![Demo](https://img.shields.io/badge/Demo-Offline%20Ready-6554C0)](scripts/demo.py)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

</div>

---

## 目录

- [项目简介](#项目简介)
- [核心功能](#核心功能)
- [系统架构](#系统架构)
- [项目文件树结构](#项目文件树结构)
- [环境要求与配置](#环境要求与配置)
- [快速开始](#快速开始)
- [业务核对与验证体系](#业务核对与验证体系)
- [会话记忆与链路追踪](#会话记忆与链路追踪)
- [运行测试](#运行测试)
- [参与贡献与协议](#参与贡献与协议)

---

## 项目简介

在真实的电商经营数据分析（Text-to-SQL）场景中，直接让大语言模型生成并执行 SQL 往往面临四大工程痛点：

1. **业务口径漂移与关联放大**：一对多关联（如订单表关联多笔退款记录）容易重复累加实付金额，时间边界、退款归属与金额精度（整数分）稍有偏差就会导致静默算错。
2. **权限越界与执行失控**：缺乏受限执行边界时，模型生成的 SQL 可能访问未授权表列、调用危险函数、执行多语句写操作，或触发慢查询与海量结果返回。
3. **多轮追问上下文断裂**：用户频繁进行简短追问（如“那 4 月呢？”、“改成退款金额”、“和上月比”），缺少结构化业务记忆会导致口径继承错误或盲目补零。
4. **修复失控与黑盒难排查**：错误重试缺乏预算与熔断约束易陷入死循环，且模型调用、SQL 执行、缓存复用与探针复查混杂在一起，线上故障难以定位。

**DataPilot-Agent** 将自然语言分析请求转化为安全、可验证的 SQL 查询与多维汇总。框架坚持**“模型负责生成候选 SQL，程序负责权限检查、预算控制、可控修复、业务核对与全链路追踪”**的设计原则，既支持零密钥、纯 CPU 的离线演示与回归验证，也可接入本机微调模型（配套 `DataPilot-RL` / `vLLM`）或远程 OpenAI / Anthropic 接口，通过命令行、Python SDK 或本机网页界面提供可靠的数据分析服务。

---

## 核心功能

- **本机会话历史**　网页按更新时间列出对话，支持搜索、重命名、切换和删除。刷新或重启服务后可重新打开历史，查看图表与报告，继续按月份或商品追问。
- **交互下钻**　在品类图表或明细表中点击品类，核对统计期、商品指标、地区和前几名后再发起查询。执行详情展示核验状态、耗时、缓存和可获得的 Token 用量。
- **分析报告与导出**　同一轮核验结果可生成 Markdown 报告、UTF-8 CSV 明细和 Excel 工作簿。报告区分经营事实、可能解释和验证建议，保留原表步骤与行号。
- **交互图表**　网页可在图表与原表之间切换。按月看趋势和变化，按商品看排行，按品类看完整净额占比。单值显示指标卡，金额与笔数分图显示。
- **多轮下钻与变化拆解**　从品类排名进入商品明细，可换指标、限定地区或固定本期商品比较上月。两月分析依次核对总览、品类和商品，摘要引用步骤与行号。
- **经营分析与评测**　支持商品排行、品类净额与退款率、购买人数与复购、月度趋势与环比。可选择内置查询或模型生成，独立评测分别报告每条路径的实际结果。
- **数据集切换与单品核对**　默认使用两表库 `demo`。启动时选择 `commerce` 可查询六表合成数据，按商品明细扣除分次退款。全期单品净销售额使用独立参考查询核对。
- **SQL 方言与字段诊断**　本机 SQL 模型生成的候选先在无业务数据的 SQLite 内存库中编译。遇到不兼容函数、字段归属错误或别名歧义时，Agent 在当前预算内请求模型修订。权限拒绝立即停止。
- **受限只读执行与细粒度授权**：会话从 SQL 资源的 `ResourcePolicy` 派生模型可见字段、合成探针和本地工具授权。默认的 [`SQLiteResource`](src/datapilot_agent/resource/sqlite_db.py) 通过预检和 SQLite 授权回调限制单条只读查询，默认限时 2 秒、最多返回 100 行，权限拒绝立即终止。
- **双路径协同与多月规划重试**：支持命令行经 `SalesTool`、SDK 经 [`ChatSession`](src/datapilot_agent/qa.py) 的直接问答，也支持 [`MainAgent`](src/datapilot_agent/agents/main_agent.py) 主模型调度与 [`PlannerAgent`](src/datapilot_agent/agents/planner.py) 多月拆解（1~24 个月、最多 4 指标），缺月或口径异常时按预算局部重规划，缺失月份不补零。
- **可选业务语义核验**：本机 `semantic-v3` 支持六项销售指标。程序解析时间、统计粒度、排序与空值约定，使用受控参考查询和可选的隔离反例检查候选。证据不足时提示用户并保留已确认的会话主题。
- **可控 SQL 自修复与风险探针复查**：按预算限制 SQL 生成与修复次数，重复 SQL 触发同一错误即熔断；提供 `F / H / I` 三种复查策略，针对单月净销售额可通过隔离内存[探针](src/datapilot_agent/verification/probe.py)检测拆分退款、同额无退款订单与月末边界等高风险陷阱，发现反例即触发修订。
- **三层会话记忆与自然追问**：按会话隔离对话轮次与业务条件，按根请求管理 SQL 结果和失败集。澄清读取已确认条件，主模型依据本轮成功委派核对用户指定的业务范围，根请求成功后统一确认。
- **统一中间件守卫与全链路预算**：通过 [`MiddlewarePipeline`](src/datapilot_agent/core/middleware.py) 与 [`sql_guards`](src/datapilot_agent/core/sql_guards.py) 统一处理动作权限、工具/SQL 预算、循环熔断、模型契约校验与端到端单调时钟截止时间，并绑定数据快照与授权版本。
- **脱敏全链路追踪与离线诊断**：内置 [`Tracer`](src/datapilot_agent/tracer/tracer.py) 自动将脱敏 Span 与链路汇总写入 JSONL（不落盘原始问题、SQL、查询结果与密钥），配套 [`scripts/trace.py`](scripts/trace.py) 离线命令行工具，支持调用树还原、耗时分位数统计与错误归因排查。

---

## 系统架构

Web 入口由 `Conversations` 管理活跃会话。启用历史后，`ConversationStore` 将会话写入独立的 SQLite 文件。恢复时先检查数据集与授权，再核对业务库快照，重建会话中的业务条件和可用消息。查询动作仍使用只读业务库。

`reporting` 在展示前冻结已核验表格、指标原值、统计范围和数据版本。预览和导出只读取该快照，不调用模型或查询数据库。

六表分析先解析统计窗口、维度、指标和排名要求。明确的单步经营问题在双模型模式下直接交给 SQL 专家。两月净额变化分析由主模型通过 `plan_monthly` 确认月份和指标，程序验证后由 `PlannerAgent` 按实际编号下钻。内置模式直接执行固定计划。模型生成的原始结果经同库参考查询核对后，再计算百分比、名次和环比。显式开启内置分析时，程序直接执行受控模板，复用同一只读执行器和渲染逻辑，未识别的问题会提示能力范围。

销售查询动作返回 `SalesQueryResult`，主模型和规划器收集执行记录。Web 保留原有的 JSON 表格，按业务口径为可视化结果附加原值、单位和维度。图表与表格共用同一次排序、排名和月份对齐，图表配置由程序生成。拒绝和超时仍保留执行明细。

### 1. 整体架构与调用流程

![DataPilot-Agent 整体架构。主模型可直接委派查询或由 PlannerAgent 拆分任务，命令行经 SalesTool 进入 ChatSession。两条路径共用澄清、SQL 生成、只读执行和结果核对流程。](docs/agent-architecture.svg)

> [查看大图](docs/agent-architecture.svg) · 实线表示调用或处理顺序，橙色虚线表示 SQL 修复，结果沿调用路径返回。

- **直接问答路径**：命令行通过 `SalesTool` 调用 `ChatSession`，Python 代码可直接调用 `ChatSession`，跳过主模型调度，由 `UserProxyAgent` 转交 `SQLAnalystAgent` 与 `AgentTeam` 执行。
- **主模型调度路径**：[`MainAgent`](src/datapilot_agent/agents/main_agent.py) 通过 [`MainClient`](src/datapilot_agent/llm/main_client.py) 判断直接回复、请求澄清或委派工具。单项查询与两月对比交给 `SalesTool`，多月分析先由 `PlannerAgent` 按指标拆解，再逐项调用并核对。

| 主模型工具 | 输入参数 | 核心用途 |
| :--- | :--- | :--- |
| `query_sales` | `question`（完整自然语言问题） | 查询单项指标，或将复杂问题拆成多个子查询 |
| `compare_months` | `target`、`baseline`（`YYYY-MM`） | 对比两个完整自然月的全库订单数、实付、退款和净销售额 |
| `plan_monthly` | `start`、`end`（含首尾月）与 `steps` | 由 [`PlannerAgent`](src/datapilot_agent/agents/planner.py) 逐项查询各月净销售额、订单数、退款或实付（最多 4 项） |

### 2. 单次 SQL 查询执行链路

![SQL 专家处理查询、执行校验和有限重试的流程](docs/query-flow.svg)

| 阶段 | 核心组件 | 处理方式 |
| :--- | :--- | :--- |
| **明确问题** | [`ClarifyAction`](src/datapilot_agent/action/clarify_action.py) | 读取会话业务快照，识别越权请求与缺失条件，按已确认条件补全简短追问 |
| **生成 SQL** | [`SQLAnalystAgent`](src/datapilot_agent/agents/sql_analyst.py) | 将问题、授权 Schema 与业务口径提交模型；中间件校验请求编号、模型版本与终态，拦截空 SQL 与截断响应 |
| **执行查询** | [`SQLAction`](src/datapilot_agent/action/sql_action.py) | 由 `ExecutionMemory` 按资源身份查询缓存。未命中时调用授权 SQL 资源并传入生效的超时和行数上限 |
| **业务复查** | [`VerifyAction`](src/datapilot_agent/action/verify_action.py) | VerifierAgent 复用 SQLAction 核对参考结果。策略可增加隔离探针，默认路径支持单月净销售额，v3 扩展到六项指标 |
| **两月核对** | [`MonthlyAction`](src/datapilot_agent/action/monthly_action.py) | 比对模型候选与固定参考口径，以整数分核对月份、列数与变化幅度，不一致或耗尽修复预算时回退参考结果 |
| **返回结果** | [`RenderAction`](src/datapilot_agent/action/render_action.py) | 统一输出 Markdown 表格、对比摘要与探针警告，合法空结果正常返回 |

<details>
<summary><b>点击展开：进阶架构细节（Agent 生命周期装配、ActionExecutor、中间件守卫与资源授权）</b></summary>

#### 1. Agent 生命周期与自定义角色装配
[`ConversableAgent`](src/datapilot_agent/core/base_agent.py) 每个实例绑定一个请求。`bind()` 绑定上下文、记忆、可选客户端、动作和中间件，`build()` 校验依赖并创建流程，`receive(request)` 进入 `generate_reply()`。状态依次流转 `NEW → BOUND → BUILT → RUNNING → BUILT`，异常退出也恢复至 `BUILT`。新请求使用新实例。固定回放可顺序重跑同一请求内容，自定义请求默认仅执行一次，可通过覆盖 `request_key` 声明回放时用于比较的内容。同一实例运行期间的重复入口会被拒绝。

- [`默认单动作流程`](src/datapilot_agent/core/workflow.py) 在 `requires_model = True` 时先执行 `thinking`，再执行 `act`。动作成功时要求 `review` 返回有效的 `AgentReviewInfo`，复核通过后才调用 `finalize`。澄清、不支持、拒绝与失败直接返回，流程本身不重试或写入对话历史。
- `SQLAnalystAgent` 保留 [`AgentTeam`](src/datapilot_agent/core/team.py) 的有限修复和业务核对，并在成功路径校验复核结果、调用 `finalize`。`MainAgent` 负责入口预检、模型委派和根请求证据确认，`PlannerAgent` 逐项执行并核对月度计划。两类编排入口在运行时拒绝同实例重入，退出时释放入口。
- 每次 `act` 收到一个 [`AgentRuntime`](src/datapilot_agent/core/agent_runtime.py)，可通过 `runtime.execute_action(self.action, payload)` 执行一次动作并原样返回结果，退出 `act` 后执行入口即失效。框架面向可信同步角色代码，不隔离任意 Python 代码。
- 接入通用文本模型时需声明 `requires_model = True` 与 `response_type`，客户端 `provider`、`model`、`prompt_version` 须与上下文一致，`generate(request, *, timeout)` 接收剩余阶段预算（秒），请求/响应匹配 `request_id`、`model_version`、`source` 且 `finish_reason == "stop"`。

以下最小示例展示了本地 [`DateAgent`](src/datapilot_agent/agents/date_agent.py) 的装配与运行（无需建库或配置模型）：

```python
from datapilot_agent.action.tool_action import ToolAction
from datapilot_agent.agents.date_agent import DateAgent, DateRequest
from datapilot_agent.core.context import AgentContext
from datapilot_agent.memory import AgentMemory
from datapilot_agent.resource.tool import date_tools

context = AgentContext("demo", "date-1", "mock", agent_name="date")
agent = DateAgent().bind(context, AgentMemory(), None, ToolAction(date_tools())).build()
result = agent.receive(DateRequest("2025-01", -1))
assert result.status == "success"
print(result.data.value.month)  # 2024-12
```

#### 2. 动作规格注册与 `ActionExecutor`
每个 SQL 请求通过[动作装配](src/datapilot_agent/core/sql_action_bindings.py)将五种动作注册到同一个 [`ActionExecutor`](src/datapilot_agent/action/executor.py)。不可变的 `ActionSpec` 绑定动作实例与精确的[输入](src/datapilot_agent/action/payloads.py) / [输出](src/datapilot_agent/action/results.py)类型；执行器在运行前后校验实例身份与类型契约，权限、预算与追踪交由中间件管道。SQL 专家在 `build()` 时创建 [`AgentTeam`](src/datapilot_agent/core/team.py) 并通过 `bind(..., workflow_config=SQLWorkflowConfig(...))` 注入时钟、事件回调、复查策略、探针资源与缓存清理选项（`ChatSession` 设置 `release_execution=True`，底层固定回放默认 `False`）。

单独注册并执行渲染动作示例：

```python
from datapilot_agent.action import ActionExecutor, ActionSpec
from datapilot_agent.action.payloads import RenderInput
from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.results import QueryResult, RenderResult
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.middleware import MiddlewarePipeline

context = AgentContext("demo", "request-1", "mock")
result = QueryResult(("净销售额分",), ((13500,),), 0.0)
executor = ActionExecutor(MiddlewarePipeline.with_defaults(()))
renderer = RenderAction()
executor.register_spec(ActionSpec(renderer, RenderInput, RenderResult))
output = executor.execute(context, renderer, RenderInput(result))
print(output.data.content if output.status == "success" else output.message)
```

#### 3. 中间件守卫、预算限制与数据/授权版本
- **守卫与预算**：[`MiddlewarePipeline`](src/datapilot_agent/core/middleware.py) 统一处理权限、预算、循环拦截、追踪与异常分类；[`sql_guards`](src/datapilot_agent/core/sql_guards.py) 追加校验 SQL 契约与动作权限。修复预算包含首次生成（离线演示 1 次，命令行/网页默认 2 次），相同 SQL 再次触发相同错误即停止重试；权限拒绝、超时与结果超限直接终止。
- **工具链路配额**：主模型单轮最多处理 4 次工具动作（同轮多查询先校验剩余名额是否足够整批）；进入月度规划后同一请求累计最多查询 8 次（含主模型已发起查询），拆段查询前校验是否剩余 2 个名额。工具动作计数、SQL 生成尝试次数与实际查库次数各自独立统计。
- **上下文与版本绑定**：子请求继承根请求的单调时钟起点、资源标签与授权，且只能收紧超时、尝试次数、行数或截止时间。会话追踪使用进程内不透明的 `snapshot_id`（默认基于 SQLite 主库与 WAL 文件状态识别更新，外部快照可通过 `SQLiteResource(..., data_version=...)` 声明）与 `permission_version`（基于策略、Schema、工具与执行限制计算）。

#### 4. 资源授权策略与本地工具调用

`ResourceRegistry` 登记资源实例时校验其声明类型和调用签名。会话冻结注册表后将 SQL 和 Schema 交给分析角色、合成探针交给复查角色、本地工具交给工具角色。各角色通过 `ResourcePack` 取资源，子包只能缩小授权范围。实例的注册名称、类型、描述或版本发生变化时，原注册表与角色包拒绝访问。

`ChatSession` 以 SQL 资源公开的 `ResourcePolicy` 生成授权 Schema、探针和工具集，并在资源策略与执行配置之间取更严格的超时和行数上限。自定义 SQL 包装器须公开转发底层真正执行的 `policy`。会话可从策略生成 Schema，资源额外声明的 Schema 或执行上限须与策略一致。注册时校验 `execute(sql, *, timeout_seconds, max_rows)` 的可调用性，实际的只读、表列、函数与执行限额由适配器和驱动落实。

仅提供 `info` 与 `execute` 的旧资源仍可注册并建立隔离上下文。缺少策略或授权字段时，SQL 分析在调用模型前终止。更换 `session.resource` 会重新装配角色授权并重置会话历史，追踪保留。直接装配 `SQLAnalystAgent` 时也会核对 Schema 与复查资源，并按策略收紧执行配置。

可信应用可在冻结前通过 `ToolResource.register(ToolSpec(...))` 注册本地工具，工具集冻结后固定定义和策略。默认演示配置授权 `month_offset`，接受 `YYYY-MM` 格式与 `-1200 ~ 1200` 的月份偏移。可用 `session.invoke_tool()` 显式调用本地工具，主模型工具列表见上表。

```python
from pathlib import Path
from datapilot_agent.resource import ResourcePolicy
from datapilot_agent.resource.sqlite_db import SQLiteResource

# 显式传入 ResourcePolicy 时默认不授权任何工具
policy = ResourcePolicy(
    allowed_columns={"orders": ("day",)},
    allowed_tools={"month_offset"},
    max_rows=20,
)
db = SQLiteResource(Path("data/demo.db"), policy=policy)
print(db.schema.tables())  # ['orders(day)']
```

在已有 `ChatSession` 上显式调用本地工具并查看统计：

```python
out = session.invoke_tool("month_offset", {"month": "2025-01", "offset": -1})
print(out.data.value.month)  # 2024-12
print(session.last_state.resource_stats["date_tools"].handler_calls)  # 1
print(session.tracer.summaries[-1]["resources"])
```

> 说明：业务库与探针均受 2 秒、100 行和请求剩余时间约束；表与函数权限在预检阶段拦截（不产生驱动调用），列权限由 SQLite 授权回调执行。客户端与会话显式选用以 `schema-v2` 结尾的提示版本时，SQL 请求规则会追加字段类型、单位和关联粒度描述。

</details>

---

## 项目文件树结构

```text
DataPilot-Agent/
├── AGENTS.md                       # 本地开发约定（Git 忽略）
├── LICENSE                         # MIT 开源协议
├── README.md                       # 项目说明文档（当前文件）
├── pyproject.toml                  # Python 包元数据与依赖声明（Python >= 3.11）
├── .env.example                    # 环境变量配置模板（模型服务、密钥与在线参数覆盖）
├── configs/                        # 运行与评测 YAML 配置
│   ├── default.yaml                # 在线入口默认超时、重试、只读执行与复查策略配置
│   └── study.yaml                  # A~I 九组对照评测配置设计
├── contracts/v1/                   # 离线接口契约 JSON Schema 与固定样例（对齐 DataPilot-RL）
├── docs/                           # 架构与流程图资源
│   ├── agent-architecture.svg      # 多智能体整体架构与双路径调用图
│   ├── project-summary.md          # 一页项目复盘
│   ├── failure-cases.md            # 五个失败案例与回归依据
│   └── query-flow.svg              # SQL 专家查询、校验与有限重试流程图
├── src/datapilot_agent/            # 核心框架源码
│   ├── core/                       # ConversableAgent、Team 编排、RunState、Context、Middleware 与预算
│   │   ├── sql_precheck.py        # 单语句、表和函数授权预检
│   │   ├── sql_validation.py      # SQLite 空库编译与字段归属诊断
│   │   └── sql_feedback.py        # 生成授权范围内的修订提示
│   ├── agents/                     # MainAgent、PlannerAgent、SQLAnalystAgent、Clarifier、Verifier、DateAgent 等
│   │   ├── planner.py              # 月度规划、子查询委派及重规划预算
│   │   └── commerce_plan.py        # 经营总览、品类与商品下钻及证据摘要
│   ├── action/                     # ActionExecutor、ActionSpec、SQL/Clarify/Verify/Monthly/Render/Tool 动作
│   │   └── commerce_render.py      # 按统计窗口展示排行、比率与环比
│   ├── evaluation/                 # 独立评测命令和三题公开样例
│   │   ├── __main__.py            # 命令行入口
│   │   ├── cases.py               # 用例读取与固定响应
│   │   ├── runner.py              # 会话隔离、执行和逐轮记录
│   │   ├── judge.py               # 结果、范围和展示判分
│   │   ├── oracle.py              # 独立 Python 逐行计算
│   │   ├── snapshots.py           # 六种边界快照
│   │   ├── metrics.py             # 任务与轮次分母、调用和延迟
│   │   ├── checkpoint.py          # 运行清单与中断恢复
│   │   └── report.py              # 汇总与脱敏报告
│   ├── resource/                   # 资源协议、注册校验、角色授权与只读执行
│   │   ├── commerce.py            # 六表建库、固定样本、批量生成与逐笔对账
│   │   ├── dialect.py             # SQLite 日期与空值函数建议
│   │   ├── schema.py              # 授权表列、主键和关联元数据
│   │   ├── registry.py            # 资源注册与冻结
│   │   ├── pack.py                # 角色资源访问与子包授权
│   │   └── session.py             # 会话资源、授权 Schema 与执行上限装配
│   ├── memory/                     # AgentMemory 聚合、追问解析与三层会话记忆
│   │   ├── base.py                # 业务快照与读写协议
│   │   ├── business_memory.py     # 会话确认、展示排名引用和待补充条件
│   │   ├── types.py               # 时间范围、实体、排序、地区和版本
│   │   ├── resolver.py            # 按会话合并显式与继承条件
│   │   ├── conversation_store.py  # 本机会话库、事务、恢复和级联删除
│   │   ├── snapshot_codec.py      # 展示快照、业务状态与报告编解码
│   │   ├── conversation_memory.py # 对话轮次与可共享历史
│   │   ├── evidence.py            # 本轮委派证据与根问题业务范围核对
│   │   ├── execution_memory.py    # 根请求 SQL 结果、候选状态与失败集
│   │   └── session_memory.py      # 三层记忆聚合与根请求释放
│   ├── verification/               # 风险评估、复查策略与隔离探针
│   │   ├── product.py             # 全期单品净销售额参考查询
│   │   ├── metrics.py              # 两表与六表指标、粒度和单位
│   │   ├── commerce_spec.py        # 解析分析维度、期限、排行和澄清
│   │   ├── commerce_reference.py   # 业务口径提示、筛选与两期对齐查询
│   │   ├── contribution.py         # 逐期核对金额和明细变化
│   │   ├── semantic_spec.py        # 单次查询的口径和时间约束
│   │   ├── sql_analysis.py         # SQLite AST 风险识别
│   │   ├── reference.py            # 受控参考 SQL 构建
│   │   ├── semantic_validator.py   # 完整结果比对与证据分级
│   │   ├── semantic_probe.py       # 双快照构造和独立预期计算
│   │   └── sales.py               # 销售指标、日期边界及参考结果核验
│   ├── tracer/                     # 脱敏 Tracer、JSONL 导出器、链路汇总与离线日志读取/统计引擎
│   ├── llm/                        # Mock、本机 vLLM/RL 服务、OpenAI、Anthropic 客户端与接口契约
│   │   └── sql_prompt.py          # 本机 SQL 提示模板与修订上下文
│   ├── reporting/                  # 本轮已核验结果的报告与导出
│   │   ├── __init__.py             # 统一导出入口
│   │   ├── builder.py              # 不可变快照、指标口径和结论来源
│   │   ├── service.py              # Markdown、CSV、ZIP 及防覆盖写入
│   │   └── excel.py                # Excel 类型、样式与原生图表
│   ├── visualization/              # 网页图表协议与选图规则
│   │   ├── __init__.py             # 图表构建入口
│   │   ├── builder.py              # 绑定来源行列、指标、单位与时间
│   │   ├── selector.py             # 按粒度和份额完整性选择图形
│   │   ├── types.py                # 图表与数据系列类型
│   │   └── validator.py            # 检查原值精度与对应行
│   ├── history_api.py              # 历史接口与品类下钻参数校验
│   ├── web.py                      # 本机 HTTP 服务、活跃会话与历史恢复
│   ├── web_static/                 # 网页对话前端界面、样式与实时步骤流展示
│   │   ├── index.html              # 聊天页面与本地资源入口
│   │   ├── app.js                  # 问答、会话与表格
│   │   ├── style.css               # 页面与 Markdown 样式
│   │   ├── marked.umd.js           # 本地 Markdown 解析
│   │   ├── history.js              # 历史列表、搜索及会话操作
│   │   ├── history.css             # 历史栏、分析进度和移动端抽屉
│   │   ├── progress.js             # 真实事件映射、执行和核验摘要
│   │   ├── drilldown.js            # 品类到商品的条件确认
│   │   ├── reports.js              # 按会话和轮次预览、下载
│   │   ├── reports.css             # 报告与移动端布局
│   │   ├── charts.js               # 图表切换、提示框与实例回收
│   │   ├── charts.css              # 图表、指标卡及小屏布局
│   │   └── echarts.min.js          # 本地 Apache ECharts，许可与声明随附
│   └── qa.py                       # ChatSession 统一会话与单题调用入口
├── scripts/                        # 命令行与服务入口脚本
│   ├── demo.py                     # 零密钥 CPU 离线演示入口
│   ├── init_demo_db.py             # 数据集选择、建库与已有数据复核
│   ├── chat.py                     # 单模型命令行单题 / 交互式问答入口
│   ├── web_chat.py                 # 启动本机网页对话服务（127.0.0.1:7860）
│   └── trace.py                    # 离线追踪日志查询、调用树还原、耗时统计与错误排查工具
├── data/                           # 只读业务库 demo.db、commerce.db 与独立历史库 conversations.db
└── reports/                        # 本地追踪日志、评测结果、导出文件
```

---

## 环境要求与配置

### 1. 运行模式与环境要求

| 配置项 | 离线演示与回归测试 | 本机 SQL 模型模式 | 远程 API / 双模型网页模式 |
| :--- | :--- | :--- | :--- |
| **Python 环境** | Python 3.11+（推荐 Conda） | Python 3.11+（推荐 Conda） | Python 3.11+（推荐 Conda） |
| **硬件依赖** | 仅 CPU，无需 GPU | 需另启本机推理服务（如 `DataPilot-RL` / `vLLM`，通常需 GPU） | 远程调用需 HTTPS 接口，双模型还需本机 SQL 服务 |
| **模型与密钥** | 无需模型权重或 API Key（内置 Mock） | 回环地址推理服务（`127.0.0.1`），无需外部密钥 | OpenAI / Anthropic 兼容 API Key；双模型主模型需支持 `tools` / `tool_calls` |
| **适用入口** | `scripts/demo.py`、`scripts/trace.py` | `scripts/chat.py`、`scripts/web_chat.py`（本地查询模式） | `scripts/chat.py`、`scripts/web_chat.py`（双模型对话模式） |

离线分析使用 `--dataset commerce --offline-analysis`，无需配置模型和密钥。只开放本地查询，不能在同一进程中切换到双模型。移除 `--offline-analysis` 后使用原有模型服务，模型失败不会自动切换到内置查询。

六表多步计划沿用请求超时、只读授权和单次查询行数限制，无需新增配置。网页响应在本地模式通过 `steps[]`、双模型模式通过 `tools[]` 返回已核对步骤，`step` 记录编号、依赖、预期输出和状态。

网页默认将对话和展示数据明文保存在本机 `data/conversations.db`，使用 Python 标准库 SQLite。适用于可信的本机单用户环境，请限制文件访问，不要在问题中粘贴密钥或敏感信息。一个历史库供一个 Web 进程使用。`--no-history` 可在本次启动时关闭历史读写，已保存的文件会保留。

Excel 导出使用 `openpyxl==3.1.5`，随项目依赖安装，无需安装 Office。已有环境请重新执行 `python -m pip install -e .`。

图表随网页本地加载 Apache ECharts 6.0.0，许可与声明见 `web_static/echarts-LICENSE.txt`、`echarts-LICENSE-d3.txt` 和 `echarts-NOTICE.txt`。浏览器需支持 Canvas，运行时无需 CDN、Node.js 或新增 Python 依赖。

初始化、CLI 和 Web 共用 `--dataset demo`（默认）或 `--dataset commerce`。Web 启动后固定使用所选数据集，切换时重启服务并新建对话。SDK 使用 `SQLiteResource("data/commerce.db", dataset="commerce")` 打开已生成的扩展库。生成数据不需要模型服务。

### 2. 克隆仓库与安装依赖

```bash
# 1. 克隆仓库并进入目录
git clone https://github.com/0xbliss300/DataPilot-Agent.git
cd DataPilot-Agent

# 2. 创建并激活 Conda 环境
conda create -n datapilot-agent python=3.11 -y
conda activate datapilot-agent

# 3. 安装本项目
python -m pip install -e .
```

依赖包含 `sqlglot==27.29.0`，用于 SQLite 语法树分析。更新旧环境时重新执行上述安装命令。

### 3. 环境变量与模型接入配置

运行在线命令行或网页对话前，在仓库根目录复制模板并按需填写 `.env`（**系统环境变量优先级高于 `.env`**，密钥仅保留在本机，切勿提交到仓库）：

```bash
# Linux / macOS
cp .env.example .env
```

```powershell
# Windows PowerShell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

- **方式 A：接入本机 SQL 模型**（客户端仅连接回环地址，可搭配 `DataPilot-RL` 的 `python -X utf8 -m datapilot.serve` 或兼容 vLLM 服务）：

```ini
LLM_PROVIDER=local
LOCAL_BASE_URL=http://127.0.0.1:8000/v1
LOCAL_MODEL=sft-v3-e2
```

本机 `local` 和 `vllm` 均保留 v1 提示，默认开启候选预检。可在 `.env` 中按客户端选择 `DATAPILOT_PROMPT_VERSION=sql-local-schema-v2` 或 `DATAPILOT_PROMPT_VERSION=sql-vllm-schema-v2`。新版按授权提供类型、主外键和 SQLite 示例，纯订单问题会缩小提示中的表范围。原生 RL 接口不使用这些模板。

显式选择 `DATAPILOT_PROMPT_VERSION=sql-local-semantic-v3` 或 `sql-vllm-semantic-v3` 可同时启用语义提示、候选预检和业务核验。SDK 可传 `semantic_validation=False` 仅关闭新增核验以便对照。策略 F 关闭合成探针，仍保留参考核对。

- **方式 B：接入远程 SQL 模型**（远程地址须使用 HTTPS，填写 API 根地址如含 `/v1`，客户端自动拼接 `/chat/completions` 或 `/messages`）：

| `LLM_PROVIDER` | 协议 | 在 `.env` 中填写的必填项 |
| :--- | :--- | :--- |
| `vllm` | 本机 Chat Completions，要求响应确认模型别名 | `VLLM_MODEL`、`VLLM_BASE_URL` |
| `rl` | 本机原生 `/v1/sql/generate`，校验请求编号、模型及停止原因 | `RL_MODEL`、`RL_BASE_URL` |
| `openai` | Chat Completions | `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` |
| `anthropic` | Messages | `ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL`、`ANTHROPIC_API_KEY` |

- **方式 C：网页双模型对话模式**（本地 SQL 专家 + 远程支持 `tools` 的主模型）：保持 `LLM_PROVIDER=local` 并填写本机 SQL 模型项，同时填写 `OPENAI_BASE_URL`、`OPENAI_MODEL` 和 `OPENAI_API_KEY`。

<details>
<summary><b>点击展开：在线参数优先级与 <code>configs/default.yaml</code> 配置项说明</b></summary>

命令行与网页启动时按以下优先级读取运行参数：**显式命令行/构造参数 > 进程环境变量 > 本地 `.env` > [`configs/default.yaml`](configs/default.yaml) > 内置默认值**（服务地址与密钥只从环境或 `.env` 读取）。离线演示与批次评测沿用各自独立预算。

| 配置项 | 默认值 | 对应环境变量 |
| :--- | :---: | :--- |
| 整轮请求时间预算 | 120 秒 | `DATAPILOT_REQUEST_TIMEOUT` |
| 单次模型调用超时 | 60 秒 | `DATAPILOT_LLM_TIMEOUT` |
| 单次 SQL 执行超时 | 2 秒 | `DATAPILOT_SQL_TIMEOUT` |
| 查询返回行数上限 | 100 | `DATAPILOT_MAX_ROWS` |
| 每个 SQL 子任务生成次数上限 | 2 | `DATAPILOT_MAX_ATTEMPTS` |
| 复查策略 / 风险阈值 / 复查比例 | `F` / `0.5` / `0.3` | `DATAPILOT_STRATEGY`、`DATAPILOT_RISK_THRESHOLD`、`DATAPILOT_PROBE_BUDGET_RATIO` |

Web 入口同时读取 `configs/default.yaml` 的 `persistence` 分组。以下参数也适用于内置分析模式。

| 配置键 | 默认值 | 用途 |
| :--- | :---: | :--- |
| `enabled` | `true` | 启用本机历史 |
| `database` | `data/conversations.db` | 会话文件，相对路径从项目根目录计算 |
| `max_active_sessions` | 32 | 内存活跃会话上限，允许 1 至 500 |
| `history_page_size` | 20 | 每页历史条数，允许 1 至 500 |
| `save_reports` | `true` | 保存报告快照，关闭时仅当前内存缓存可用 |

命令 `python -X utf8 scripts/chat.py --strategy I --request-timeout 30 "查询订单数"` 将本轮 SQL 问答与修订的总时间预算设为 30 秒，核对与探针在适用时共用这份预算。网页端从等待模型队列开始计时，逾期返回结果会被框架丢弃并停止后续任务。

</details>

---

## 快速开始

安装后无需复制 `.env` 即可完成以下离线流程。启动网页后打开 `http://127.0.0.1:7860`，输入“对比最近两个完整月，净销售额为什么下降？哪些品类影响最大？继续分析下降最多品类的前三款商品。”，可查看图表、下载报告并在重启后恢复历史。

```bash
python -X utf8 scripts/demo.py
python -X utf8 scripts/trace.py show --last --format text
python -X utf8 -m datapilot_agent.evaluation --suite sample
python -X utf8 scripts/init_demo_db.py --dataset commerce
python -X utf8 scripts/web_chat.py --dataset commerce --offline-analysis
```

### 第一步：在 CPU 上运行离线演示

无需配置任何模型或密钥，在仓库根目录执行以下命令即可验证环境：

```bash
python -X utf8 scripts/demo.py
```

首次运行会自动创建 `data/demo.db`（覆盖 2023 年 11 月至 2025 年 4 月，共 144 笔合成订单与 59 条退款；已有旧库可先备份后运行 `python -X utf8 scripts/init_demo_db.py` 增量补齐缺失月份）。预期输出如下：

```text
provider=mock max_attempts=1 sql_timeout=2s max_rows=100
source=mock request_id=demo-001 executions=1
| 2025 年 3 月净销售额（分） |
| ---: |
| 13500 |
```

> `executions=1` 表示本次实际查询 SQLite 一次。示例问题为 **“2025 年 3 月净销售额是多少？”**：按下单月统计并扣除订单全部成功退款（退款表无退款日期，须先按 `order_id` 汇总退款再 `LEFT JOIN` 订单表，避免一对多关联放大实付金额），最终 3 月净销售额为 `8,500 + 5,000 = 13,500 分（135 元）`。

<details>
<summary><b>点击展开：演示订单明细核对表与预设 SQL</b></summary>

| 下单日期 | 实付（分） | 成功退款（分） | 计入 3 月净销售额（分） |
| :--- | :---: | :---: | :---: |
| `2025-03-01` | 10,000 | 1,000 + 500 | 8,500 |
| `2025-03-10` | 5,000 | 0 | 5,000 |
| `2025-04-01` | 7,000 | 0 | 0 |
| **合计** | - | - | **13,500** |

```sql
WITH r AS (
    SELECT order_id, SUM(cents) AS total FROM refunds GROUP BY order_id
)
SELECT SUM(o.paid_cents - COALESCE(r.total, 0))
FROM orders o LEFT JOIN r ON o.id = r.order_id
WHERE o.day >= '2025-03-01' AND o.day < '2025-04-01'
```

相关源码：[演示数据](src/datapilot_agent/resource/sqlite_db.py) · [预设口径与 SQL](src/datapilot_agent/llm/mock_client.py) · [演示入口](scripts/demo.py)

</details>

可选的六表库使用固定种子 42。首次初始化生成 2025 年 3,000 笔订单，重复运行逐行复核，发现差异时停止并保留原文件。

```bash
python -X utf8 scripts/init_demo_db.py --dataset commerce
```

预期输出包含 `commerce-v1`、6,037 条明细、3,013 条退款和净销售额 54,730,796 分。

### 第二步：命令行单题与多轮交互问答

无需密钥即可核对四类分析。以下命令使用完整演示库。

```bash
python -X utf8 scripts/chat.py --dataset commerce --offline-analysis "2025年商品销量前5名"
python -X utf8 scripts/chat.py --dataset commerce --offline-analysis "哪个品类退款金额率最高"
python -X utf8 scripts/chat.py --dataset commerce --offline-analysis "2025年期间复购率"
python -X utf8 scripts/chat.py --dataset commerce --offline-analysis "最近三个完整月走势如何"
```

可核对的结果为商品 F 销量 427 件，食品退款金额率 13.95%，期间复购 492/499 人（98.60%）。2025 年 10～12 月净额依次为 43,395.31、48,143.53 和 42,869.56 元。

配置模型服务后，可用以下问题核对六表库。全年商品 A 实付 18,000 分，退款 1,500 分，净额为 165.00 元。

```bash
python -X utf8 scripts/chat.py --dataset commerce "商品 A 的净销售额是多少？"
```


配置好 `.env` 后，使用 [`scripts/chat.py`](scripts/chat.py) 直接调用 SQL 专家（不经过 `MainAgent`）：

```bash
# 单题查询（每次新建独立会话）
python -X utf8 scripts/chat.py "按月统计订单数和净销售额，单位为元"

# 本机 SQL 服务就绪后可核对 SQLite 按月分组
python -X utf8 scripts/chat.py "按月统计订单数和实付金额，依次返回月份、订单数、实付金额分，按月份升序。"

# 启用风险复查策略 I 并限制整轮预算 30 秒
python -X utf8 scripts/chat.py --strategy I --request-timeout 30 "2025年3月的净销售额，单位分"

# 在 .env 选用与服务匹配的 semantic-v3 后核对一对多退款
python -X utf8 scripts/chat.py --strategy I "按订单编号升序返回每个订单的编号和退款次数，包含零次。"

# 进入多轮交互会话（支持上下文追问与 /reset 重置）
python -X utf8 scripts/chat.py
```

在交互模式中依次输入以下内容，可验证年份/指标继承与会话重置行为（前两轮返回 `13,500` 分与 `7,000` 分，`/reset` 后追问“那 4 月呢？”会直接提示补充年份与指标，不触发模型调用）：

```text
2025 年 3 月净销售额是多少，单位分？
那 4 月呢？
/reset
那 4 月呢？
exit
```

**导出本轮分析**　使用完整演示库执行下列命令，指定目录下会生成 Markdown、Excel 和包含三份明细的 CSV 子目录，分别有 2、6、4 行数据。

```bash
python -X utf8 scripts/chat.py --dataset commerce --offline-analysis --export all --output-dir reports/exports "对比最近两个完整月，净销售额为什么下降？哪些品类影响最大？继续分析下降最多品类的前三款商品。"
```

`--export` 可选 `markdown`、`csv`、`excel`、`all`。目录默认是 `reports/exports`，同名文件自动追加序号。交互模式下输入 `/export excel` 或 `/export all` 导出当前结果，`/reset` 清空引用。

### 第三步：启动本机网页对话（支持双模型协作）

仅体验内置指标时，可执行以下命令，打开 `http://127.0.0.1:7860` 后选择本地查询，输入“哪个品类退款率最高”，再补充“退款金额率”。

```bash
python -X utf8 scripts/web_chat.py --dataset commerce --offline-analysis
```

**体验历史与下钻**　点击“月度趋势”，在追问区选择“上月各品类净销售额排行”。点击柱形或切换到表格点击品类，选择华东、净销售额和前 3 名。点击“开始分析”后下载报告。侧栏的“···”可重命名对话。手机上点击“历史”打开侧栏。

刷新网页或重启同一服务后，从历史列表重新打开对话，输入“换成实付金额”，应保留原品类和华东筛选。若在品类排行后重新打开对话，可用“那11月呢”继续分析同一指标。展开“执行详情”查看用量和阶段时间，未上报的 Token 标为“未提供”。点击右上角服务状态可重新检测连接。

临时关闭历史时使用以下启动命令。

```bash
python -X utf8 scripts/web_chat.py --dataset commerce --offline-analysis --no-history
```

输入上面的两月问题，在结果下方点击“预览报告”，选择 Excel、Markdown 或 CSV 并点击“下载”。单表直接下载带 UTF-8 BOM 的 CSV，多表打包为 ZIP。仅导出已核验的展示行，Top N 和其余合计按原表保留。下载的报告可能包含业务明细，请妥善保管。

打开 `http://127.0.0.1:7860`，在内置分析模式点击“月度趋势”。使用完整演示库时，2025 年 12 月净额为 42,869.56 元，环比下降 10.95%。点击“金额变化”查看带正负号的柱状图，切换“表格”核对原值。点击“换一组”可查看复购率与地区分析。

| 示例问题 | 展示方式 | 完整演示库核对值 |
| :--- | :--- | :---: |
| 2025年商品销量前5名 | 横向条形图 | 商品 F 为 427 件 |
| 全年各品类净额占比 | 环形图 | 整体净额 547,307.96 元 |
| 2025年期间复购率 | 指标卡 | 492 / 499，98.60% |

在内置分析模式点“连续下钻”，然后按下表逐轮追问。完整演示库将 2025 年 12 月作为最近完整月。输入“取消”可放弃待补条件，启用历史时，网页输入 `/reset` 会保留消息和报告并清空追问条件。关闭历史时该命令新建内存会话。

| 顺序 | 输入 | 可核对的结果 |
| :---: | :--- | :--- |
| 1 | 上月各品类净销售额排行 | 食品第一，净额 8,981.55 元 |
| 2 | 第一名里面哪些商品贡献最大，列前三 | 食品下的商品 35、商品 47、商品 K |
| 3 | 换成实付金额 | 保留月份、品类和前三名，按实付重新排名 |
| 4 | 和前一个月比呢 | 按本期名单对齐 11 月数据，商品 35 实付增加 975.99 元 |
| 5 | 只看华东 → 取消地区限制 | 依次添加、移除地区条件 |
| 6 | 不限品类，重新看全店 | 清除品类与依赖该品类的商品名单 |

也可点“变化拆解”，或在终端直接运行下面的命令。

```bash
python -X utf8 scripts/chat.py --dataset commerce --offline-analysis "对比最近两个完整月，净销售额为什么下降？哪些品类影响最大？"
```

完整演示库的净销售额减少 5,273.97 元，家居减少 2,091.53 元。网页可切换“净额贡献”“两期对比”“变化率”，展开每一步的 SQL 和表格核对行号。再问“只看下降最多的品类，列出影响最大的三款商品”可复查该品类明细。

图例可切换趋势系列，较长序列可拖动缩放条。点击“放大”查看明细，按 `Esc` 收起。提示框显示时间、单位、完整名称及指标口径。零值保留，缺月和空值断开，分母为零时显示不可计算。仅当品类互斥、份额完整、各项非负且总额为正时显示环形图。截取前几名或统计去重人数时不会绘制环形图。空集、无销量名单、未经核验的结果或图表加载失败时保留表格。

若使用模型生成，先关闭同端口的离线服务。启动本机 SQL 推理服务并完成 `.env` 配置（`LLM_PROVIDER=local`；如需双模型模式另填 `OPENAI_*` 配置）后，启动本机网页服务：

```bash
python -X utf8 scripts/web_chat.py
# 如需六表库，停止上面的服务后运行
python -X utf8 scripts/web_chat.py --dataset commerce
```

在浏览器打开 `http://127.0.0.1:7860`，可实时查看调用步骤、生成 SQL、表格结果与资源调用统计。两个模式各有 6 个示例，点击卡片直接发送，点击“换一组”浏览更多问题。建议先在本地查询中点击“销售概览”，再点击“那4月呢？”体验连续追问。双模型模式会向配置的 API 发送问题、近期对话和部分查询结果。

| 对话模式 | 推荐示例问题 | 默认演示库预期现象 / 核对要点 |
| :--- | :--- | :--- |
| **本地查询** | `2025 年 3 月净销售额是多少，单位分？` → 追问 `那 4 月呢？` | 依次返回 `13,500` 分与 `7,000` 分，验证追问继承 |
| **双模型对话** | `2025 年 4 月相比 3 月净销售额为什么下降？结合订单数和退款分析。` | 净销售额下降 65 元（48.15%），退款减少 15 元抵消部分降幅 |
| **双模型对话** | `2024 年上半年哪个月净销售额最高、哪个月最低？结合订单数和退款分析。` | 触发 `PlannerAgent` 多月拆解，查看各指标执行顺序与汇总结果 |

> **会话与安全边界**：切换模式会开启独立对话，服务端内存最多保留 32 个会话；双模型模式仅向主模型发送本次问题、最近 6 轮可共享问答及业务规则（过滤本地 SQL 问答、拒绝与失败记录，普通查询最多回传 10 行）。请仅在本机使用并避免将端口暴露到公网。

### 第四步：在 Python 代码中调用

```python
from pathlib import Path
from datapilot_agent.llm.mock_client import DEMO, MockLLMClient
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.sqlite_db import SQLiteResource

# 1. 离线 Mock 快速验证（需先运行 scripts/demo.py 生成 data/demo.db）
db = SQLiteResource(Path("data/demo.db"))
session = ChatSession(MockLLMClient(), db, max_attempts=1)
print(session.submit(DEMO, ["2025 年 3 月净销售额（分）"]))
```

接入真实模型时，将客户端替换为 `ChatClient.from_env(Path(".env"))`（每个用户独享一个 `ChatSession` 实例以隔离会话）：

```python
from datapilot_agent.llm.chat import ChatClient

session = ChatSession(ChatClient.from_env(Path(".env")), db)
print(session.ask("2025 年 3 月净销售额是多少，单位分？"))
print(session.ask("那 4 月呢？"))
```

---

## 业务核对与验证体系

品类下钻使用已核验表格的品类编号和当期时间范围，图表按来源行定位。提交前可修改指标、地区和 Top N。后端校验维表编号、支持的时间表达、指标、地区与 1 至 100 的名次数量，再走原问答与只读核验流程。对比结果下钻默认查看本期商品排行。

报告按步骤、数据行和列名标注来源。完整演示库中，实付变化 −5,952.39 元，退款减少贡献 +678.42 元，合计净额变化 −5,273.97 元。若退款增加，还需核对原因与商品批次。部分步骤失败时列明缺失章节，未核验结果不单独生成报告。Excel 汇总页后依次是趋势、品类、商品和口径说明，用户、地区等明细按需增页。金额按原列单位保留，百分比使用原始分子分母计算。零值保留，缺数据或不可计算的数值留空并标注批注。

**六表经营变化核对**　目前支持相邻两个自然月，可限定华东、华北或华南。按下单日归属收入与退款，明细退款先按明细编号合并。程序以整数分检查每期实付减退款等于净额，再核对全店与品类、目标品类与商品的两期金额和差额。实付贡献为本期减基期，退款贡献为基期减本期。按变化额升序选择下降最多的品类，商品默认展示前三项及其余合计。全部品类均未下降时停止下钻。销量、金额可以加总，去重人数不做跨组累加。

经营计划最多委派 8 次查询、重规划 2 次。分组超限时按编号分批取数，全部批次通过核验后才排序。缺月、部分失败或预算终止时标明缺失项，保留已完成表格，整轮不更新已确认条件。数据只能说明金额贡献，无法证明价格、促销或库存变化。

### 六表库的统计口径与验收范围

`users` 关联订单，`categories` 关联商品。每笔 `orders` 包含一至多条 `order_items`，每条明细对应一个 `products` 商品。明细实付已含数量。按订单统计时先按 `order_id` 汇总退款，按商品或品类统计时先按 `item_id` 汇总退款，再左连接对应明细。净额按下单日归属，包含次月或次年的成功退款。

固定两单样本的商品 A、B 净额分别为 105.00 元和 40.00 元。完整库另有一笔 2 月商品 A 实付 60.00 元。单品核对覆盖“商品 A 的净销售额是多少？”这类全期问题。订单级查询沿用兼容的单月和双月核对，原两表反例探针只在 `demo` 使用。六表库按以下规则处理经营问题。

| 分析 | 口径与展示 |
| :--- | :--- |
| 商品排行 | 销量按已支付件数，未推算退货件数。“卖得最好”先澄清指标。按指标降序、编号升序，同值并列，最多返回指定项数 |
| 品类贡献 | 同期品类净额除以整体净额。跨品类的订单和人数须重新去重 |
| 两种退款率 | 退款金额率以实付为分母，退款订单率以品类内去重订单数为分母。显示分子、分母与百分比 |
| 用户 | 购买人数按用户去重。客单价为实付除以订单数。统计期内至少两单计为复购，复购率以同期购买人数为分母 |
| 月度趋势 | 演示库最后完整月为 2025 年 12 月，最近三个月为 10～12 月。按月列出实付、退款、净额、订单及相对上月的变化额和变化率 |

默认分析窗口为演示数据年。支持明确年月、季度、半年和最近 1～12 个完整月。分母为零显示“不可计算”，缺月或前月缺失显示“缺数据”。内置分析只处理已定义的指标和粒度，复杂筛选、按排名指代和连续下钻仍有限制。金额先以整数分计算，展示为元。

### Day12 最终验收

2026-12-29 在 Windows、Python 3.11.18 上复测。六表使用同一套 60 项任务，每次共 70 轮。正确、错答、未答只统计查询轮，任务通过数另含控制任务。P95 按所有根请求计算，包括澄清与拒绝。

| 数据与路径 | 任务通过 | 正确 / 错答 / 未答 | 多轮完成 | 调用 / 查库 | P95 毫秒 |
| :--- | :---: | :---: | :---: | :---: | ---: |
| day052-v1/A 两表固定 SQL | 36/36 | 36 / 0 / 0 | — | 0 / 36 | 0.886 |
| demo-3 公开回放 | 2/3 | 2 / 1 / 0 | — | 4 / 4 | 5.507 |
| commerce-v1 固定回放 | 60/60 | 58 / 0 / 0 | 10/10 | 58 / 116 | 25.129 |
| commerce-v1 内置分析 | 60/60 | 58 / 0 / 0 | 10/10 | 0 / 58 | 13.882 |
| commerce-v1 本机模型（Day07 历史） | 17/60 | 11 / 0 / 47 | 3/10 | 95 / 83 | 13,189.117 |

两表固定 SQL 以历史人工期望核对结果，仅计只读执行时间。回放调用为模拟请求。内置分析覆盖受支持的业务口径。本轮本机模型服务未连接，真实模型数据取自 12 月 28 日，双模型未重测。公开仓库包含三题样例、六表建库与离线分析，完整题库、浏览器回归脚本和原始报告仅在开发环境保留。详见 `docs/project-summary.md` 和 `docs/failure-cases.md`。

### Day07 六表基线

2026-12-28 使用 `commerce-v1`、本机 `sft-v3-e2`、`sql-local-v1`、策略 F、每题最多生成两次。40 道 SQL 单题按四类各 10 道，另有 10 段多轮任务和 10 道澄清或拒绝题。10 道留出单题未用于提示调试。除基础库外，候选还要在分次退款、同额、跨月、零金额与空月、并列、复购六份数据上复用同一条 SQL。

| 运行路径 | 首次正确 | 最终正确 | 所有快照正确 | 多轮完成 |
| :--- | :---: | :---: | :---: | :---: |
| 真实模型首次基线 | 1/40 | 1/40 | 1/40 | 1/10 |
| 修正字段诊断、补充关联提示后复测 | 4/40 | 4/40 | 3/40 | 3/10 |
| 固定响应回放 | 40/40 | 40/40 | 40/40 | 10/10 |
| 内置分析 | 40/40 | 40/40 | 40/40 | 10/10 |

**真实模型限制**　复测中商品、品类、趋势均为 0/10，用户为 4/10。留出题 1/10。应答的 58 轮中有 47 轮未答。澄清 7/7，拒绝 5/5。推荐先用内置分析验证支持范围，模型生成仍需逐题检查。

<details><summary><b>点击展开：复测未通过题号与主要原因</b></summary>

- `product-01` 至 `product-10` 全部失败，出现明细关联、字段归属、SQL 执行和结果核对问题。
- `category-01` 至 `category-10` 全部失败，出现超行数、未知字段、别名错误、执行错误与权限拒绝。
- `user-03/04/06/07/08/10` 失败，涉及复购和多指标统计。`user-02` 在基础库正确，零金额与缺月快照未通过。
- `trend-01` 至 `trend-10` 最终均被拒绝，部分初次候选返回月份行但未通过口径核对。
- `multi-03/04/05/06/07/09/10` 未完成。首轮失败时不能继承未经核验的主题。`multi-02/08` 在基础库完成，末轮在零金额与缺月快照未通过。

</details>

### Day05 本机真实推理

配套的 DataPilot-RL 使用 FastAPI 和 Transformers 提供 Chat Completions。两个本机客户端的地址都以 `/v1` 结尾。配套服务使用 `vllm` 协议入口，原生 `rl` 客户端需要另行提供对应路由。保持旧版 `local` 配置也可正常对话。

本地开发评测使用同级 DataPilot-RL 仓库、CUDA、基座和适配器。下文记录评测方法。测试集、评测脚本和生成的报告仅保存在开发环境，公开仓库的离线演示可通过 `scripts/demo.py` 运行。

五条固定样例在独立的四表训练提示下比较输入 Token、停止原因、SQL 和执行结果。实际执行仍限两表只读库。修复样例注入固定错误反馈。两轮真实问答与八条开发回放使用两表业务提示。八条是两个月份各四种问法，不能据此推断策略收益。H 与 I 从首轮成功且可复查的共同题集各选 30% 向下取整，随机种子 42，批次 I 使用风险排序。单独的两轮链路将阈值设为 0 以验证探针。

### Day05.1 SQL 生成可靠性

| 组别 | 两表提示 | 候选编译诊断 | 最多生成次数 |
| :--- | :--- | :--- | :---: |
| A | v1 | 关闭 | 1 |
| B | schema-v2 | 关闭 | 1 |
| C | v1 | 开启 | 3 |
| D | schema-v2 | 开启 | 3 |

使用 `ChatSession`、三笔合成订单、两笔退款、策略 F 和贪心解码。A/C、B/D 各共享一次真实首轮生成，后续修订重新调用模型。通过 SDK 的 `ChatSession(..., sql_validation=False)` 可复现旧检查路径。生产默认最多生成两次。A/C 与 B/D 的差异包含诊断和重试两项影响。

- `manifest.json` 记录 RL 模型和训练模板，实际业务提示版本见 `cases.jsonl`。金额单位为分，按有序行和列数核对，空行集、NULL 与零分别判分。4 道权限题要求零模型调用、零查库，单独统计。
- `summary.json` 汇总首次与最终正确题数、错误类别和用量。首轮诊断取同一候选在增强组的分类。`real_calls` 只数实际推理，Token 包含回放首轮。`elapsed_ms` 为本组实耗，`paired_ms` 在回放时补入真实首轮推理时间。两条历史 SQL 只用于独立回放，错误反馈由 Agent 生成，修订调用真实服务。
- 空库 `EXPLAIN` 按可信表结构解析列、别名和 CTE，兼容性诊断只识别有限函数。通过后仍执行原有只读授权检查。不会自动改写 SQL。编译通过的查询仍可能出现连接重复或业务口径错误。

### Day05.2 SQL 业务语义正确性

内置订单数、实付金额、退款金额、净销售额、退款次数和退款订单数。金额按整数分计算，日期按下单日解析成左闭右开区间。逐单净额先汇总同一订单的退款，未退款订单扣零。统计退款次数时只计匹配的退款行。未知过滤条件、复杂多指标查询或授权不足时不强行套用参考口径。

SQL 通过授权预检后，程序分析外连接、重复计数、金额去重和日期边界等风险。风险本身不触发修订。核验优先识别可信模板，其余受支持查询用 SQLAction 比对列数、重复行、显式顺序、整数、NULL 和空集。策略 I 对达到阈值的候选额外执行两个合成快照，每个子任务最多一次双快照机会。修订仍按原预算重新核验，参考答案不会替换普通查询的模型输出。

以下为本地评测设计，评测脚本和数据仅保存在开发环境。

| 组别 | 提示 | 新增语义核验 | 隔离探针 |
| :--- | :--- | :--- | :--- |
| A | v1 | 关闭 | F |
| B | schema-v2 | 关闭 | F |
| C | semantic-v3 | 关闭 | F |
| D | semantic-v3 | 开启 | F |
| E | semantic-v3 | 开启 | I，阈值 0.5 |

五组均启用候选预检，保留已有业务检查，每轮最多生成三次。C/D/E 仅复用相同提示的真实首轮，修订实时推理。独立判分保留原题 36 道、新增开发题 30 道和留出题 34 道。10 道拒绝题单独计分。最终正确要求原库结果匹配，多快照正确另要求同一候选在四个变体上均匹配。追问计入上文成本，未确认的上文不能计为答对。对照耗时补回共享推理耗时，不能用作并发服务延迟。标注回放独立统计可执行错误的检出与正确写法的误报。

### 业务结果核验

单月订单数、实付金额、退款金额、净销售额和月度计划会检查指标、日期区间和分组粒度。命中内置模板可省去额外查库。其他可核验的写法通过同一授权、预算和缓存执行参考查询，额外访问计入 `sql_calls`，复用计入 `cache_hits`。发现冲突后在原有尝试预算内修订，重复错误触发熔断。

这套核验只覆盖受支持的销售口径。无法确认的结构化查询会提示“查询口径尚未充分核验”，保留之前确认的业务条件。即使参考值相同，也不能证明任意复杂 SQL 语义等价。

### 1. 单月净销售额风险复查与九组对照设计

为避免“SQL 语法正确但业务口径算错”，框架内置基于规则风险打分与隔离内存探针的复查机制：

- **策略 `F`（默认）**：仅修复 SQL 执行错误，不触发额外探针复查。
- **策略 `H`（随机抽检）**：在线对适用请求按 `30%` 概率抽检；离线对照使用种子 `42` 无放回抽取。
- **策略 `I`（风险触发）**：风险打分关注退款明细直接关联、外连接右表过滤、金额 `DISTINCT` 去重与月末边界；在线达到阈值 `0.5` 时触发，离线按风险降序、题号升序分配名额（题数 × `0.3` 向下取整）。
- **隔离探针机制**：[`probe.py`](src/datapilot_agent/verification/probe.py) 在独立内存库中通过两次合成查询检查**拆分退款、同额无退款订单与下月首日边界**；发现反例后在原生成预算内触发修订（修订后不再追加探针），探针故障则保留业务结果并附加警告，`probe_calls` 与业务 `sql_calls` 独立统计。

[`configs/study.yaml`](configs/study.yaml) 定义了 A~I 九组离线对照实验配置（覆盖基座模型、SFT、GRPO 单轮与多轮自修复及 `F / H / I` 复查策略）：

| 组别 | 模型版本 | 最大尝试次数 | 复查策略 | 说明 |
| :---: | :--- | :---: | :---: | :--- |
| `A / B / C` | `base` / `sft-v1` / `grpo-v1` | 1 | `none` | 单轮生成基线对比 |
| `D / E / F` | `base` / `sft-v1` / `grpo-v1` | 3 | `F` | 执行错误反馈自修复对比 |
| `G` | `grpo-single-v1` | 1 | `none` | 单轮优化模型基线 |
| `H / I` | `grpo-v1` | 3 | `H` / `I` | 复用 C 组首轮结果，对照随机抽检与风险触发探针复查 |

> 离线批次对照调用方式：冻结同一批首轮成功、非空且适用的题目后，通过 `Policy.batch("H", scores)` 或 `Policy.batch("I", scores)` 共享策略实例，传入 `ChatSession(..., max_attempts=3, policy=policy)` 并逐题调用 `session.ask(question, item_id=题号)`。

### 2. 两月经营对比核对与多月重规划

- **两月对比核对**：对可识别的两月对比问题，`AgentTeam` 先让模型生成候选 SQL，再按固定口径查询参考值（同 SQL 复用请求缓存），由 `MonthlyAction` 以整数分逐项核对月份、列数与数值；一致时采用模型结果，不一致或修复耗尽时采用参考结果，缺失月份不补零。例如演示库中 2025 年 4 月相比 3 月：订单数 `2 → 1`、实付 `150 元 → 70 元`、退款 `15 元 → 0 元`、净销售额 `135 元 → 70 元`（下降 **65 元 / 48.15%**）。
- **多月分析与重规划**：`PlannerAgent` 支持连续 **1~24 个月**、单次计划最多 **4 项不同指标**的全库统计，校验逐月单行整数输出及“实付 − 退款 = 净销售额”恒等关系。遇到缺月、格式不符、超限或修复失败时，可保留已完成指标并仅对缺失项改写时间范围或拆段重查（每个计划最多重规划 2 次、累计最多委派 8 次子查询）；权限拒绝立即终止，重试后仍缺月则停止汇总而不将缺失值当零。

---

## 会话记忆与链路追踪

### 1. 三层会话记忆与连续追问

[`AgentMemory`](src/datapilot_agent/memory/session_memory.py) 在进程内按三层管理上下文。命令行 `/reset` 或 `session.reset()` 会更换 `conv_id`、清空三类记忆并保留脱敏追踪。

| 记忆组件 | 作用域 | 写入与释放规则 |
| :--- | :--- | :--- |
| [`ConversationMemory`](src/datapilot_agent/memory/conversation_memory.py) | 每会话最近 20 轮完整对话 | 根请求记录问题、回复与状态；重试与内部工具调用不计轮次；失败轮次仅保留通用回复 |
| [`BusinessMemory`](src/datapilot_agent/memory/business_memory.py) | 每会话最多 1 份已确认条件与 1 份待补充条件 | 已确认条件为结构化业务状态或受权限约束的复杂单月模板。澄清仅通过 `BusinessReader` 读取，根请求通过 `BusinessStore` 提交。显式输入优先于继承及默认值，每轮复核权限 |
| [`ExecutionMemory`](src/datapilot_agent/memory/execution_memory.py) | 单次根请求及其子任务 | 同会话、根请求、快照、权限版本、资源身份和行数上限下，去首尾空白后的相同 SQL 可复用执行结果。失败集按子任务隔离，根请求退出时统一清理 |

网页端的历史记录与模型可读的近期上下文分开保存。每轮开始先写占位，结束后在同一事务提交展示结果、已确认条件和可选报告。启动时将上次未完成的轮次标为中断。恢复不会重放动作、SQL、探针、临时缓存或待澄清条件。双模型模式下直接由本地处理的轮次仍只供本地使用。执行 SQL 和详细错误仅在当前响应中展示。

| 操作 | 结果 |
| :--- | :--- |
| 新建 | 保留旧会话，首次提问时建立新记录 |
| 重置分析条件 | 保留展示历史和报告，后续追问从空上下文开始 |
| 删除 | 确认后删除该会话与关联快照，已下载的文件仍由用户保管 |
| 数据版本变化 | 允许查看原结果与已保存报告，需要新建对话重新查询 |
| 授权变化 | 隐藏授权不匹配的会话，拒绝读取和接续 |

六表业务快照保留上次实际展示的实体编号与名称。按展示次序解析“第一名”，并列时按编号升序。上次成功结果为空、引用有歧义或数据版本变化时先澄清。切换数据库会重置会话。多步计划中的子查询不独立提交条件，追踪中可查看 `planner.run`、`planner.query`、`planner.check` 和分批时的 `planner.replan`。

纯概念问题可直接解释，同时要求实际数字的问题必须取得查询证据。主模型按月份、比较关系和分组粒度核对工具结果。对可识别的单指标结果按指标归并，同口径冲突时停止确认，一致时由程序渲染，保留空表、NULL 和零的区别。只有根请求可以确认业务条件，提交前再次检查预算和授权。复杂单月追问仍兼容受权限限制的原问题模板。

主模型、重规划和 SQL 生成共享模型阶段计时。调用前预算耗尽不计次，调用后超时计一次且 Token 留空。同步客户端可能在截止时间之后才返回，迟到结果会被丢弃。

结构化单月单指标查询有唯一匹配的单列标量结果时，程序按实际返回值和根请求单位渲染答复，并将该答复记入主模型历史。比如 3 月订单数查得 2 单，主模型摘要写成 999 单时，用户和后续对话仍只接收实际的 2 单。多项匹配和复杂分析仍依赖各自的业务核对，主模型摘要暂无逐数核验。

使用 SDK 装配自定义根请求时，通过 `AgentMemory.commit_business(context, state, fallback_question=...)` 提交确认条件，通过 `save_pending(context, pending)` 与 `cancel_pending(context)` 更新待补充条件。旧 `memory.confirm()` 已移除，`memory.business` 和 `memory.topics` 提供只读访问。

典型连续追问行为（从新会话开始，按箭头依次输入；输入“取消”可放弃待补充条件）：

| 多轮输入序列 | 默认演示库预期行为 |
| :--- | :--- |
| `3月净销售额下降多少` → `2025年，和上月比` | 先追问年份与基准；补充后对比 2025-03 与 2025-02，因 2 月无订单明确提示缺失月份而非补零 |
| `2025年3月净销售额` → `和上月比` → `改成退款金额` → `按百分比展示` | 依次继承月份与比较方式并切换至按下单日归属的退款金额；缺少 2 月数据时不计算百分比 |

> 相对时间说明：“和上月比”以已确定目标月为准；单独问“上月净销售额”按业务时区（默认 `Asia/Shanghai`）在根请求开始时冻结当天日期，可通过 `ChatSession(client, resource, reference_date=date(2025, 4, 15), timezone="Asia/Shanghai")` 显式注入参考日期。

替换 `session.resource` 后，会话使用新的会话编号、数据快照和授权标签，重新开始累计对话与业务上下文。已完成的脱敏追踪仍可按原会话编号排查。

<details>
<summary><b>点击展开：自定义资源缓存标识与请求释放</b></summary>

默认按资源实例隔离执行结果。可信包装器在访问同一数据和授权边界时，可为 `cache_identity` 指定相等的可哈希值或同一个不可哈希对象。缺少标识或标识为 `None` 时沿用实例隔离。根请求结束时会尝试释放所有登记的执行缓存，首个清理异常由调用方接收。

</details>

六表库的单品核对复用当前请求的权限、快照和执行缓存。追踪中 `sql_purpose=reference` 标记参考查询，实际执行计入 `sql_calls`，命中缓存计入 `cache_hits`，不计入 `probe_calls`。

六表经营分析只在核验成功或内置查询成功后确认条件。支持“那 2 月呢”等同维度追问及排名口径补充。内置查询标记为 `templates`，模型调用数为零。评测器另行计算标准答案和回放快照，这些操作不计入用户请求成本。

### 2. 离线链路追踪与故障排查

v3 的 `semantic.decision` 记录 `VERIFIED`、`MISMATCH`、`UNVERIFIED`、`NOT_APPLICABLE` 或 `VERIFICATION_ERROR`。只有已核验的业务结果可确认主题。汇总分别统计语义核验、冲突、修订、参考查库与探针调用。`semantic_elapsed_ms` 统计解析、分析、比对和决策阶段，探针单独计时。

<details><summary>本机会话接口</summary>

只接受本机回环服务允许的来源。请求体为 JSON，管理接口按服务端会话编号定位。

| 方法与路径 | 用途 |
| :--- | :--- |
| `GET /api/conversations` | 按更新时间倒序分页，可传标题关键词 `q` 和起始偏移 `offset` |
| `POST /api/conversations` | 新建会话，可传布尔值 `dual` |
| `GET /api/conversations/{id}` | 读取会话模式、历史轮次与只读状态 |
| `PATCH /api/conversations/{id}` | 修改 `title`，长度 1 至 80 个字符 |
| `DELETE /api/conversations/{id}` | 删除会话及关联记录 |
| `POST /api/conversations/{id}/reset` | 以空对象重置上下文 |
| `POST /api/chat` | 使用原有会话问答，品类下钻可附加 `drill` 条件 |

</details>

网页的 `/api/chat` 最终响应可返回 `report_id`。向 `/api/reports/preview` POST 仅含 `session` 和 `report_id` 的 JSON 可读取 Markdown，向 `/api/reports/export` 另加 `format`（`markdown`、`csv` 或 `xlsx`）下载。内存最多缓存 128 份报告，单份最多 20,000 个单元格且表格文本总量不超过 1,000,000 字节。启用历史与报告保存时，内存淘汰或服务重启后可按需恢复报告。

网页 `/api/chat` 的单次查询或 `tools[]` 可带 `visualization`，普通 JSON 与流式最终结果使用同一结构。每条系列的 `rows` 和 `column` 从零开始定位原表，`raw` 保存整数或分子分母对，`text` 保存同表显示值。六表经营分析的金额用分计算、按元显示，单品原始查询保留分。切换视图、图例和缩放只读取浏览器内已有结果，不增加模型调用或 SQL 执行次数。

演示、命令行与网页入口分别将脱敏追踪写入 `reports/demo-trace.jsonl`、`reports/chat-trace.jsonl` 与 `reports/web-trace.jsonl`（并在同目录生成 `*-summary.jsonl`）。使用 [`scripts/trace.py`](scripts/trace.py) 可完全离线地排查任意请求（默认合并三个日志并输出 JSON，加 `--format text` 切换终端表格与调用树）：

```bash
# 查看最近 5 条链路概览
python -X utf8 scripts/trace.py list --limit 5 --format text

# 按会话 ID 筛选全部链路
python -X utf8 scripts/trace.py list --conv-id <conv_id> --limit 10 --format text

# 查看最近一条或指定 trace_id 的完整调用树、终态、模型版本与复查报告
python -X utf8 scripts/trace.py show --last --format text
python -X utf8 scripts/trace.py show --trace-id <trace_id> --format text

# 统计全量耗时（均值 / P50 / P95）、Token、查库与复查指标，以及按根请求分类的错误报告
python -X utf8 scripts/trace.py stats --format text
python -X utf8 scripts/trace.py errors --format text

# 指定单个或多个日志文件排查
python -X utf8 scripts/trace.py show --last --file reports/demo-trace.jsonl --format text
```

<details>
<summary><b>点击展开：追踪字段规范、统计口径与 Tracer 留存/导出机制</b></summary>

- **SQL 诊断**　`sql.validate` 记录预检，`sql.execute` 记录业务资源调用。`dialect_error_count`、`schema_error_count`、`precheck_rejection_count` 按事件统计。`repair_attempts` 按实际修订次数统计。`first_attempt_success`、`repair_success` 和 `final_success` 表示流程通过情况，业务正确率由评测端独立判定。
- **标识与提示版本**：`conv_id` 标识会话、`root_request_id` 标识用户提问、`parent_request_id` 指向直接委派方，`request_id` 区分主模型、规划与各 SQL 子任务，`candidate_id` 区分同一 SQL 任务的修订候选。主模型、规划与本机 SQL 默认分别使用 `main-v1`、`planner-v1`、`sql-local-v1`；HTTP 返回模型标识与请求不符会终止，未返回标识记录 `model_verified=false`。
- **关键指标口径**：
  - **耗时**：`end_to_end_ms` 包含排队时间，`self_ms` 扣除直接子阶段时间；离线 Mock 耗时不代表真实服务表现。
  - **模型与 Token**：主生成、重规划、SQL 生成分别计数，调用后失败也计入次数。失败调用的用量保留为空。仅输入与输出用量均上报时计入 `usage_reported_calls`，缺报时 `total_tokens` 为 `null`（已知部分见 `known_input_tokens` / `known_output_tokens`）。
  - **查库与修订**：业务 SQL 按进入资源执行器次数统计（含进入后失败）；探针 SQL 与缓存命中（`sql.cache`）单独计数；`retry_count` 统计第 2 次及后续实际 SQL 生成。
  - **复查与错误**：策略选中计触发、探针通过或检出反例计完成、`revised_unverified` 标识修订后未复查；`errors` 按根请求归为 `recovered`、`warning` 与 `terminal`，同一错误码沿父子传播只计一条链。
- **留存与导出**：`Tracer(max_pending=1000)` 按已完成 Span 数限制内存，空间不足按完成顺序淘汰最早整条链路并累计 `dropped_traces` / `dropped_records`。`export()` 支持 JSONL 路径或自定义导出器，`release(target)` 导出并释放已确认链路。日志读取器按 `(trace_id, span_id)` 去重并自动跳过坏行、缺根、多根、断链与环。

</details>

---

## 运行测试

安装后可运行内置三题评测。第二题先生成错误字段再修复，第三题故意以退款次数冒充退款金额，预期首轮 1/3、最终 2/3、修复 1/2。零分母为 N/A。首轮和最终 SQL 正确率均保留超时与未答题。

```bash
python -X utf8 -m datapilot_agent.evaluation
# 模拟在一题后中断，将下一行的 RUN_ID 替换为命令输出的目录名
python -X utf8 -m datapilot_agent.evaluation --limit 1
python -X utf8 -m datapilot_agent.evaluation --resume RUN_ID
```

本地报告位于 `reports/agent-eval/<run_id>/`，包含运行清单、逐题 JSONL、失败记录、汇总 JSON 与中文报告。仅复用配置、题库和快照一致的完整任务，配置发生变化时新建目录。多轮按完整会话计分。模型调用、查库、参考、缓存和探针单独计数，缺失 Token 标记未知。`summary.json` 的 `groups` 按类别列出任务、查询轮、候选结果、耗时、缓存和调用成本。`candidate_successes` 含缓存复用，`queries` 仅计实际查库，`all` 表示整体。完整题库和原始记录仅本地保留。

公开仓库可通过离线演示和追踪查询检查安装、只读执行与结果渲染，无需模型服务或密钥。

```bash
python -X utf8 scripts/demo.py
python -X utf8 scripts/trace.py show --last --format text
```

<details><summary><b>点击展开：已有本地 tests 目录时运行专项与全量回归</b></summary>

以下命令仅适用于保留本地测试集和配套评测脚本的开发环境。先运行 `python -m pip install -e ".[test]"` 安装测试依赖。

```bash
# 最终验收的退款、空值、追问恢复和分组统计
python -X utf8 -m unittest tests.test_day12 -v

# 六表 60 个任务。依次运行固定响应、内置查询、本机模型
python -X utf8 -m datapilot_agent.evaluation --suite commerce
python -X utf8 -m datapilot_agent.evaluation --suite commerce --provider templates
python -X utf8 -m datapilot_agent.evaluation --suite commerce --provider local
# --category 可选 product、category、user、trend、multi、control
python -X utf8 -m unittest tests.test_day07 -v

# 连续下钻、条件修改、固定名单、变化对账和计划终止
python -X utf8 -m unittest tests.test_day08 -v

# 图表原值、选图、空值、单值、双模型工具与本机 HTTP
python -X utf8 -m unittest tests.test_day09 -v

# 会话持久化、重启恢复、历史授权、异常与下钻
python -X utf8 -m unittest tests.test_day11 -v

# 报告快照、三种文件回读、跨会话隔离与下载
python -X utf8 -m unittest tests.test_day10 -v

# 七类业务场景、CLI 与 Web 入口、六表对账、权限和单品核验
python -X utf8 -m unittest tests.test_end_to_end tests.test_commerce -v

# 语义约束、反例、修订、记忆和评测隔离
python -X utf8 -m unittest tests.test_semantic_spec tests.test_sql_analysis tests.test_semantic_probe tests.test_day052 tests.test_semantic_integration tests.test_semantic_validator tests.test_semantic_repair -v

python -X utf8 -m unittest tests.test_sql_reliability tests.test_day05 tests.test_llm_clients tests.test_local -v

# 跨组件最终验收，覆盖真实临时 SQLite 与模拟模型
python -X utf8 -m unittest tests.test_final_acceptance -v

# 1. 核心框架、生命周期、中间件、资源统计与固定回放专项测试
python -X utf8 -m unittest tests.test_agent_lifecycle tests.test_agent_request_scope tests.test_agent_workflow_boundary tests.test_non_sql_agent tests.test_core_framework tests.test_middleware tests.test_resource_stats tests.test_demo -v

# 2. 三层记忆、追问解析与会话隔离回归测试
python -X utf8 -m unittest tests.test_business_resolver tests.test_memory_integration tests.test_memory_isolation tests.test_memory_trace tests.test_conversation_memory tests.test_execution_memory tests.test_memory_business_boundary tests.test_memory_evidence tests.test_memory_cache_boundary -v

# 3. 命令行、主模型调度、网页服务、追踪与单月复查回归测试
python -X utf8 -m unittest tests.test_local tests.test_main_agent tests.test_agent_orchestration tests.test_web tests.test_team tests.test_session tests.test_tracer tests.test_chat tests.test_verification -v

# 4. 资源注册、角色权限和工具冻结回归测试
python -X utf8 -m unittest tests.test_resource_registry tests.test_resource_policy tests.test_resource_session tests.test_resource_runtime tests.test_tool_resource -v

# 5. 运行完整测试集
python -X utf8 -m unittest discover -s tests -v
```

</details>

> **契约基线说明**：请求、响应与错误的 JSON Schema 及固定样例保存在本仓库 [`contracts/v1/`](contracts/v1/)（对齐 `DataPilot-RL` 提交 `7b2c243`），无需额外克隆 `DataPilot-RL` 即可完成离线数据类与 Mock 契约校验；线上真实推理服务兼容性仍需另行联调。

---

## 参与贡献与协议

欢迎提交 Issue 反馈问题、提出新特性或直接发起 Pull Request：

1. 如有本地 `AGENTS.md`，先阅读其中的开发与文档同步约定。
2. Fork 本仓库并创建特性分支（`git checkout -b feat/your-feature`）。
3. 完成修改后运行离线演示，并在 PR 中说明验证范围和结果。
4. 提交清晰的 Commit 信息并推送到分支，随后发起 Pull Request。

本项目采用 [MIT License](LICENSE) 开源协议。
