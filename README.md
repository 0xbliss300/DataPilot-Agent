<h1 align="center">DataPilot-Agent</h1>

<p align="center"><strong>面向电商数据分析的 Text-to-SQL 多智能体框架</strong></p>

<p align="center">
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+" /></a>
  <a href="src/datapilot_agent/resource/sqlite_db.py"><img src="https://img.shields.io/badge/SQLite-read--only-003B57?logo=sqlite&logoColor=white" alt="SQLite 只读执行" /></a>
  <a href="scripts/demo.py"><img src="https://img.shields.io/badge/Demo-offline-6554C0" alt="离线演示" /></a>
</p>

<p align="center">
  <a href="#agent-设计">Agent 设计</a> ·
  <a href="#项目结构">项目结构</a> ·
  <a href="#本地部署">本地部署</a> ·
  <a href="#接入模型">接入模型</a> ·
  <a href="#网页对话">网页对话</a> ·
  <a href="#会话与追踪">会话与追踪</a> ·
  <a href="#运行测试">运行测试</a>
</p>

DataPilot-Agent 将自然语言问题转换为 SQL，在只读 SQLite 中查询订单和退款，返回查询表格、两月经营对比或多月指标汇总。模型负责生成候选 SQL，程序负责权限检查、执行、重试和月度结果核对。

想先验证环境，可以直接[运行离线演示](#本地部署)。配置好模型后，可以使用[命令行](#命令行问答)或[网页对话](#网页对话)。

## Agent 设计

### 整体架构与调用流程

![DataPilot-Agent 整体架构。主模型可直接委派查询或由 PlannerAgent 拆分任务，命令行直接进入 ChatSession。两条路径共用澄清、SQL 生成、只读执行和结果核对流程。](docs/agent-architecture.svg)

[查看大图](docs/agent-architecture.svg) · 实线表示调用或处理顺序，橙色虚线表示 SQL 修复。结果沿调用路径返回。

- **直接问答**时，命令行或 Python 代码通过 `ChatSession` 提交问题，跳过主模型调度。
- **主模型调度**时，`MainAgent` 可直接回答或请求澄清。需要查数时，单项查询和两月对比交给 `SalesTool`，多月分析先由 `PlannerAgent` 按指标拆解，再逐项调用同一个工具。

例如，查询“2024 年上半年哪个月净销售额最高，同时看看订单数”时，主模型给出起止月份和两项指标。`PlannerAgent` 分别查询每月净销售额和订单数，检查月份是否齐全，再找出净销售额最高的月份及对应订单数。若某项结果缺少月份，规划器保留已完成的指标，只为缺失的那一项调整查询方式。

### 如何装配一个 Agent

[ConversableAgent](src/datapilot_agent/core/base_agent.py) 每个实例绑定一个请求。调用 `bind()` 绑定上下文、记忆、可选客户端、动作和中间件，再用 `build()` 校验依赖并创建流程。重复构建复用同一流程。调用 `receive(request)` 会进入 `generate_reply()`，状态依次为 `NEW → BOUND → BUILT → RUNNING → BUILT`。异常退出也会恢复到 `BUILT`。同一实例不能重绑或重入，新请求请创建新实例。

安装项目后，可在 Python 中运行下面的 [DateAgent](src/datapilot_agent/agents/date_agent.py) 示例。它只调用本地月份偏移工具，无需建库或配置模型。`"mock"` 是上下文中的版本标识，客户端传入 `None`。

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

[默认单动作流程](src/datapilot_agent/core/workflow.py) 仅在角色需要模型时执行 `thinking`，随后运行 `act`。成功时由 `review` 检查数据，通过后才调用 `finalize`。澄清、不支持、拒绝和失败都会直接返回，即使标记为可重试也不会自动重试。流程不会自动写入对话历史。

自定义角色需声明请求类型和动作输入、输出类型，并显式授权新的动作名。每次 `act` 都会收到一个 [AgentRuntime](src/datapilot_agent/core/agent_runtime.py)，可读取上下文、尝试序号和候选编号，检查预算，并通过 `runtime.execute_action(self.action, payload)` 执行一次动作。必须原样返回这次调用的结果，退出 `act` 后执行入口失效。框架只适用于可信的同步角色代码，不能隔离任意 Python 代码。

接入[通用文本模型](tests/test_non_sql_agent.py)时，设置 `requires_model = True` 并声明 `response_type`。客户端的 `provider`、`model`、`prompt_version` 要与上下文一致，`generate(request, *, timeout)` 接收剩余阶段预算（秒）。请求和响应都要携带匹配的 `request_id` 和 `model_version`，响应还要匹配 `source` 且 `finish_reason == "stop"`。文本字段由角色定义，示例用 `content`。超时或契约不符时不会执行后续动作。

### 一次查询如何执行

[ChatSession](src/datapilot_agent/qa.py) 为每个问题创建请求，由 `UserProxyAgent` 转交给 `SQLAnalystAgent`。[AgentTeam](src/datapilot_agent/core/team.py) 用独立的 `RunState` 记录本次请求的生成次数、查库次数、缓存命中和停止原因。

每个 SQL 请求通过 [动作装配](src/datapilot_agent/core/sql_action_bindings.py) 把五种动作注册到同一个 [ActionExecutor](src/datapilot_agent/action/executor.py)。不可变的 `ActionSpec` 绑定动作实例和精确的输入输出类型。执行器在运行前核对实例身份和[输入类型](src/datapilot_agent/action/payloads.py)，并检查动作返回的[结果类型](src/datapilot_agent/action/results.py)。权限、预算和追踪仍由中间件管道处理。每个动作通过 `run(context, payload)` 返回 `ActionOutput`。模型生成与重试由团队调度。

SQL 专家在 `build()` 时直接创建 `AgentTeam`，由团队统一管理重试预算。每次 `act` 只提交当前候选的查询动作。调用 `bind(..., workflow_config=SQLWorkflowConfig(...))` 可传入时钟、事件回调、复查策略、探针资源、样本编号及缓存清理选项。复查策略须与上下文一致。`ChatSession` 设置 `release_execution=True`，请求结束后释放执行缓存。底层固定回放保留原位置参数和默认值 `False`，允许复用同一请求的执行记录。旧 SQL 回放客户端仍可提供 `generate(request)`，在线客户端需支持关键字参数 `timeout`。

![SQL 专家处理查询、执行校验和有限重试的流程](docs/query-flow.svg)

| 阶段     | 组件                                                        | 处理方式                                                                                                                                                 |
| -------- | ----------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 明确问题 | [ClarifyAction](src/datapilot_agent/action/clarify_action.py)    | 按规则识别越权请求、缺失的数据和需要补充的比较条件。按当前会话已确认的主题补全简短的月份追问。                                                                     |
| 生成 SQL | [SQLAnalystAgent](src/datapilot_agent/agents/sql_analyst.py) | 将问题、授权表结构和业务口径交给模型。中间件检查请求编号、模型版本和生成状态，拦截空 SQL 和截断响应。                                                    |
| 执行查询 | [SQLAction](src/datapilot_agent/action/sql_action.py)        | 先查缓存，再通过 [SQLiteResource](src/datapilot_agent/resource/sqlite_db.py) 执行单条只读查询。数据库按表、列和函数授权，默认限时 2 秒，最多返回 100 行。 |
| 单月复查 | [VerifyAction](src/datapilot_agent/action/verify_action.py) | 启用复查时按策略选择候选，用合成数据检查净销售额口径。反例可触发修订，探针故障会随结果显示警告。 |
| 两月核对 | [MonthlyAction](src/datapilot_agent/action/monthly_action.py) | 比对候选与参考结果并计算变化，金额使用整数分。 |
| 返回结果 | [RenderAction](src/datapilot_agent/action/render_action.py)  | 将查询结果、比较摘要与警告一起输出，空结果正常返回。                                                                       |

开发时，旧的 `run(context, sql)` 和 `run(result)` 分别改用 `SQLInput` 和 `RenderInput`。以下离线示例用一行模拟数据单独注册并执行渲染动作。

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

**修复预算**包含首次生成。离线演示只生成一次，命令行和网页默认每个 SQL 子任务最多生成两次。遇到可修复的字段或语法错误时，模型会收到上次 SQL 和错误提示。相同 SQL 再次出现相同错误时停止重试。权限拒绝、超时和结果超限直接终止查询。

### 中间件如何约束查询

[中间件管道](src/datapilot_agent/core/middleware.py) 统一执行动作的权限、预算、循环检查、追踪和异常分类。通用模型守卫核对请求和响应身份以及生成终态。[SQL 专用守卫](src/datapilot_agent/core/sql_guards.py) 另外校验 SQL 生成契约及动作权限，原有守卫导入路径仍可用。SQL 循环熔断直接使用执行记忆中当前请求的失败集合，进入修订时记录一次 SQL 与错误码，其他 SQL 子任务拥有各自的失败记录。

主代理与 SQL 团队通过同一个动作规格工厂创建独立的澄清动作。继承主题、补充条件等直接走 SQL 的追问会一次性复用同一会话与请求内的解析结果，并保留 `memory.resolve` 和适用的 `memory.merge` 追踪。入口澄清失败时记录本次请求失败并终止。普通查询和规划子任务按自己的问题解析，SQL 执行前仍经过权限检查。

主代理和规划器通过已注册的动作委派查数、两月比较与月度规划，后置钩子可观察结构化结果。主模型链路默认最多处理四次工具动作。模型在同一轮返回多项查询时，管道先确认剩余名额足以处理整批，再逐项执行和计数。进入月度规划后，同一请求最多查询八次，包含主模型已发出的查询。规划器需要拆成两段查询时，先检查是否还剩两个名额，预算不足时在首段前停止。重复查询触发循环拦截，已经执行的结果仍可展示。工具动作的计数与 SQL 生成尝试次数、实际数据库执行次数各自独立。

### 请求上下文与限制

`ChatSession` 在构造时确定模型、执行和整轮时间限制。显式传入的旧构造参数优先于 `OnlineConfig` 中对应的默认值，SQL 超时和行数还受资源自身上限约束。`max_attempts`、`llm_timeout`、`prompt_version` 和 `request_timeout` 等会话属性供读取。调用 `root_context()` 时会冻结当前复查配置，提交时复查配置须与会话相符。

子请求继承根请求的计时起点、资源标签和授权。子请求可以收紧模型超时、生成次数、SQL 超时、行数与截止时间。同角色使用同一模型和提示版本，跨角色可声明各自的模型和提示版本。外部传入的总预算须使用同一个单调时钟，起点不得晚于当前时间，排队时间计入预算。同步步骤在调用前后检查截止时间，并将剩余时间传给支持超时的客户端。阻塞调用仍需自行遵守超时，框架会丢弃逾期返回的结果。

会话追踪使用不透明的 `snapshot_id` 和 `permission_version`，标签只在同一进程内可比较。默认 SQLite 快照根据主库和 WAL 的文件状态识别普通更新，文件状态检测无法提供跨查询的事务快照。使用 `SQLiteResource(..., data_version=...)` 时，调用方需随外部数据快照更新版本并重新绑定资源。自定义资源若没有声明数据版本能力，使用会话内资源标签，同一实例的数据变化需要由资源自己发布。授权标签依据已知的策略、表结构、工具和执行限制计算，未知策略按会话隔离。

### 两月对比如何核对

例如，先问“净销售额下降多少？”，再补充“2025年4月比3月，按百分比”。团队先让模型生成候选 SQL，再按固定口径查询参考值。两次查询都经过 `SQLAction`，相同 SQL 可命中同一请求的缓存。`MonthlyAction` 核对月份、列数和各项整数值。结果一致时采用模型结果，结果不一致或可修复错误耗尽预算时采用参考结果。权限拒绝和超时直接停止，缺失月份不补零。

| 演示库指标 | 2025 年 3 月 | 2025 年 4 月 |
| ---------- | -----------: | -----------: |
| 订单数     |            2 |            1 |
| 实付金额   |       150 元 |        70 元 |
| 退款金额   |        15 元 |         0 元 |
| 净销售额   |       135 元 |        70 元 |

**净销售额下降 65 元（48.15%）。** 订单少了 1 单，平均每单实付从 75 元降至 70 元，实付总额减少 80 元。退款减少 15 元，抵消了部分降幅。仅凭这三笔订单无法判断订单量下降的原因。

这项核对只覆盖能识别的两月查询，普通 SQL 即使执行成功，也可能选错统计口径。

### 可选的主模型调度

[MainAgent](src/datapilot_agent/agents/main_agent.py) 可以直接回答、请求澄清，或通过 [MainClient](src/datapilot_agent/llm/main_client.py) 选择工具。主模型需要支持工具调用，命令行问答可独立运行。

| 工具               | 输入                                           | 用途                                                                                                                |
| ------------------ | ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `query_sales`    | `question`，一条完整的自然语言问题           | 查询单项指标，或将复杂问题拆成多个子查询                                                                            |
| `compare_months` | `target` 和 `baseline`，格式为 `YYYY-MM` | 对比两个完整自然月的全库订单数、实付、退款和净销售额                                                                |
| `plan_monthly`   | `start`、`end`（含首尾月）和 `steps`     | [PlannerAgent](src/datapilot_agent/agents/planner.py) 按计划逐项查询各月的净销售额、订单数、退款或实付，最多选择四项 |

普通查询每轮最多调用四次工具，重复子问题会提前停止，同轮相同 SQL 可复用结果。工具调用次数、生成 SQL 的次数和查库次数分别统计。比如一次月度对比可能只生成一条 SQL，却需要查库两次。

### 多月分析与重新规划

`PlannerAgent` 支持连续 1 至 24 个月的全库统计，每次计划最多选择四个不同指标。它会检查每个月是否恰好返回一行、数值是否为整数。如果同时查询了实付、退款和净销售额，还会逐月核对“实付 − 退款 = 净销售额”。

遇到缺月、格式不符、查询超限或 SQL 修复失败时，主模型可以改用起止日期筛选，或将时间范围拆成两段。每个计划最多重新规划两次，累计最多委派八次子查询。权限拒绝会立即终止计划。重试后仍缺少月份时，程序停止汇总，不把缺失值当零。

## 项目结构

```text
DataPilot-Agent/
├── configs/                  # 运行配置与对照实验设计
├── src/datapilot_agent/
│   ├── core/                 # Team 编排、RunState、上下文与中间件
│   ├── agents/               # MainAgent、用户代理、澄清与 SQL 分析
│   ├── action/               # 查询执行与表格渲染
│   ├── resource/             # 授权 Schema、只读查询、隔离探针与本地工具
│   ├── memory/               # 对话轮次、业务条件与请求执行记录
│   ├── tracer/               # 请求耗时记录与 JSONL 导出
│   ├── llm/                  # Mock、本地模型、OpenAI、Anthropic 和生成契约
│   ├── web.py                # 本机 HTTP 服务与会话管理
│   ├── web_static/           # 对话页面、样式与实时事件展示
│   └── qa.py                 # ChatSession 与单题入口
├── scripts/
│   ├── init_demo_db.py       # 初始化演示数据库
│   ├── chat.py               # 单模型命令行
│   ├── web_chat.py           # 启动网页对话
│   └── demo.py               # 运行固定查询
├── data/                     # 本地 SQLite 演示库
├── reports/                  # 本地运行生成的追踪记录
├── tests/                    # 单元测试与演示回归测试
├── pyproject.toml            # Python 包与依赖
└── README.md
```

## 本地部署

### 在 CPU 上运行离线演示

使用 Python 3.11+ 和 Conda，无需模型权重、GPU 或 API 密钥。已有项目和已安装依赖的环境时，在仓库根目录运行最后一行即可。

```bash
git clone https://github.com/0xbliss300/DataPilot-Agent.git
cd DataPilot-Agent
conda create -n datapilot-agent python=3.11 -y
conda activate datapilot-agent
python -m pip install -e .
python -X utf8 scripts/demo.py
```

脚本使用固定的 Mock 响应，不读取模型配置。首次运行会创建 `data/demo.db`（2023 年 11 月至 2025 年 4 月，共 144 笔合成订单和 59 条退款）。已有旧演示库可先备份，再运行 `python -X utf8 scripts/init_demo_db.py` 追加缺失月份，已存在订单的月份保持原样。后续运行复用已有数据库。使用默认样例数据时，终端输出如下。

```text
provider=mock max_attempts=1 sql_timeout=2s max_rows=100
source=mock request_id=demo-001 executions=1
| 2025 年 3 月净销售额（分） |
| ---: |
| 13500 |
```

`executions=1` 表示本次运行实际查询了一次 SQLite。每次启动脚本都会创建新的会话记忆。

### 核对演示结果

> 2025 年 3 月净销售额是多少？

演示按下单月统计，扣除这些订单的全部成功退款。下表列出 2025 年 3 月和 4 月的三笔订单，其中一笔在 4 月 1 日下单，因此只计入前两笔。

| 下单日期       | 实付（分） | 成功退款（分） | 计入 3 月净销售额（分） |
| -------------- | ---------: | -------------: | ----------------------: |
| 2025-03-01     |     10,000 |    1,000 + 500 |                   8,500 |
| 2025-03-10     |      5,000 |              0 |                   5,000 |
| 2025-04-01     |      7,000 |              0 |                       0 |
| **合计** |            |                |        **13,500** |

退款表没有退款日期，无法按退款发生月统计。第一笔订单分两次退款。查询先按订单汇总退款，再关联订单表，这样实付金额只计算一次。最终净销售额为 **135 元**。

<details>
<summary>查看演示使用的 SQL</summary>

```sql
WITH r AS (
    SELECT order_id, SUM(cents) AS total FROM refunds GROUP BY order_id
)
SELECT SUM(o.paid_cents - COALESCE(r.total, 0))
FROM orders o LEFT JOIN r ON o.id = r.order_id
WHERE o.day >= '2025-03-01' AND o.day < '2025-04-01'
```

`LEFT JOIN` 保留没有退款的订单，`COALESCE` 将缺失的退款金额按零处理。

</details>

[演示数据](src/datapilot_agent/resource/sqlite_db.py) · [问题、业务口径与预设 SQL](src/datapilot_agent/llm/mock_client.py) · [演示入口](scripts/demo.py)

## 接入模型

`scripts/chat.py` 直接使用 SQL 专家，只需选择一个模型。它不调用 `MainAgent`，也不读取 `configs/default.yaml`。在仓库根目录创建 `.env`，已有文件时直接编辑。系统环境变量优先。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

### 本机 SQL 模型

在 `.env` 中填写以下配置，模型名应与本机服务一致。客户端只连接回环地址。

```dotenv
LLM_PROVIDER=local
LOCAL_BASE_URL=http://127.0.0.1:8000/v1
LOCAL_MODEL=sft-v3-e2
```

如果使用配套的 DataPilot-RL，请在另一个终端进入该仓库，准备好 CUDA、Transformers、PEFT、服务依赖、基座模型和 V3-e2 LoRA 权重，再启动推理服务。已有兼容服务时可跳过这一步。

```powershell
conda activate datapilot-rl
python -X utf8 -m datapilot.serve
```

### 远程 SQL 模型

| `LLM_PROVIDER` | 协议             | 在 `.env` 中填写                                                 |
| ---------------- | ---------------- | ------------------------------------------------------------------ |
| `openai`       | Chat Completions | `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY`          |
| `anthropic`    | Messages         | `ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL`、`ANTHROPIC_API_KEY` |

远程地址须使用 HTTPS。填写 API 根地址（通常含 `/v1`），客户端会追加 `/chat/completions` 或 `/messages`。请只使用可信服务，密钥保存在本机。模型会收到问题、表结构和业务规则，修复时还会收到上次 SQL 和错误提示。

### 在线请求配置

命令行与网页启动时按以下优先级读取配置。显式参数优先，其次是环境变量（同名时进程环境覆盖本地 `.env`），然后是 [configs/default.yaml](configs/default.yaml)，最后使用内置默认值。服务地址和密钥只从环境或 `.env` 读取。离线演示和批次评测沿用各自的预算。

| 配置项 | 默认值 | 环境变量 |
| --- | --- | --- |
| 整轮请求时间 | 120 秒 | `DATAPILOT_REQUEST_TIMEOUT` |
| 单次模型调用 | 60 秒 | `DATAPILOT_LLM_TIMEOUT` |
| 单次 SQL 执行 | 2 秒 | `DATAPILOT_SQL_TIMEOUT` |
| 查询返回行数上限 | 100 | `DATAPILOT_MAX_ROWS` |
| 每个 SQL 子任务的生成次数上限 | 2 | `DATAPILOT_MAX_ATTEMPTS` |
| 复查策略、风险阈值、复查比例 | F、0.5、0.3 | `DATAPILOT_STRATEGY`、`DATAPILOT_RISK_THRESHOLD`、`DATAPILOT_PROBE_BUDGET_RATIO` |

例如，运行 `python -X utf8 scripts/chat.py --strategy I --request-timeout 30 "查询订单数"`，本轮总预算为 30 秒。网页从等待模型队列开始计时。主模型、重规划、SQL 修订、核对和探针共用一个截止时间，每次调用最多使用剩余时间。旧客户端若不支持中途取消，程序在调用返回时丢弃超时结果并停止后续任务。

### 命令行问答

回到 DataPilot-Agent 根目录，在已激活的 `datapilot-agent` 环境中运行。第一条命令执行单题，第二条进入交互会话。

```powershell
python -X utf8 scripts/chat.py "按月统计订单数和净销售额，单位为元"
python -X utf8 scripts/chat.py
```

在同一窗口中依次输入以下内容。前两轮应分别得到 13,500 分和 7,000 分。第三行重置会话，再问 4 月时应提示补充年份和指标，且不调用模型。

```text
2025 年 3 月净销售额是多少，单位分？
那 4 月呢？
/reset
那 4 月呢？
exit
```

月份追问会沿用上一条成功问题中的年份和指标。单题命令每次创建新会话，测试连续追问时请使用交互模式。

### 在 Python 中调用 SQL 专家

先运行离线演示创建数据库。以下代码在仓库根目录执行，用固定请求验证会话、SQL 执行和表格渲染。

```python
from pathlib import Path

from datapilot_agent.llm.mock_client import DEMO, MockLLMClient
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.sqlite_db import SQLiteResource

db = SQLiteResource(Path("data/demo.db"))
session = ChatSession(MockLLMClient(), db, max_attempts=1)
print(session.submit(DEMO, ["2025 年 3 月净销售额（分）"]))
```

接入真实模型后，用下面的代码替换最后两行。每个用户独享一个会话，连续追问时复用同一实例。

```python
from datapilot_agent.llm.chat import ChatClient

session = ChatSession(ChatClient.from_env(Path(".env")), db)
print(session.ask("2025 年 3 月净销售额是多少，单位分？"))
print(session.ask("那 4 月呢？"))
```

## 单月净销售额复查

配置好模型后，可在命令行启用风险复查。离线回归使用固定 SQL，无需密钥。

```bash
python -X utf8 scripts/chat.py --strategy I "2025年3月的净销售额，单位分"
python -X utf8 -m unittest tests.test_verification -v
```

默认 F 只修复执行错误。在线 H 对适用请求以 30% 概率抽检，I 在风险分达到 0.5 时复查。规则关注退款明细关联、外连接右表过滤、金额去重和月末边界，只用于排序和触发。双月问题沿用原有核对流程。

[探针](src/datapilot_agent/verification/probe.py) 仅支持演示库已知规则下的单月净销售额（整数分、单行单列）。两次内存查询检查拆分退款、同额无退款订单和下月首日。发现反例后在原生成预算内修订，修订后不再追加探针。未找到反例不能保证答案正确。探针运行失败时保留业务结果并提示。追踪中的 `probe_calls` 与业务 `sql_calls` 分开统计。

离线对照先冻结同一批首轮成功、非空且适用的题目。将题号到风险分的映射传入 `Policy.batch("H", scores)` 或 `Policy.batch("I", scores)`，每组共享一个策略实例，传给 `ChatSession(..., max_attempts=3, policy=policy)`，逐题调用 `session.ask(question, item_id=题号)`。默认 H 用种子 42 无放回抽取，I 按风险降序、题号升序选择。两组名额均为题数乘 0.3 后向下取整。零名额时无法比较。实际完成数与调用量需另行核对。

## 网页对话

先按[本机 SQL 模型](#本机-sql-模型)启动推理服务，并在 Agent 仓库的 `.env` 中设置 `LLM_PROVIDER=local`。网页的两种模式都使用本机 SQL 模型。本地查询无需外部密钥。

如果还要使用双模型对话，请保留 `LLM_PROVIDER=local`，另外填写 `OPENAI_BASE_URL`、`OPENAI_MODEL` 和 `OPENAI_API_KEY`。主模型接口需要支持 Chat Completions 的 `tools` 和 `tool_calls`。

在另一个终端进入 DataPilot-Agent 根目录，启动[本机服务](scripts/web_chat.py)。

```powershell
conda activate datapilot-agent
python -X utf8 scripts/web_chat.py
```

打开 [DataPilot 对话页面](http://127.0.0.1:7860)，选择模式并提问。页面实时显示调用步骤，查询完成后可查看 SQL、结果和调用次数。

| 模式 | 示例问题 | 可以核对的结果 |
| --- | --- | --- |
| 本地查询 | 2025 年 3 月净销售额是多少，单位分？再追问“那 4 月呢？” | 默认演示库分别为 13,500 分和 7,000 分 |
| 双模型对话 | 2025 年 4 月相比 3 月净销售额为什么下降？结合订单数和退款分析。 | 两月净销售额相差 65 元，退款减少抵消了部分降幅 |
| 双模型对话 | 2024 年上半年哪个月净销售额最高、哪个月最低？结合订单数和退款分析。 | 查看多月计划、各指标的执行顺序与汇总结果 |

**会话与数据范围**　切换模式会开启独立对话，服务端在内存中最多保留 32 个会话。双模型模式调用主模型时，会发送本次问题、最近六轮中可共享的问答和业务规则。历史视图会过滤本地 SQL 问答、拒绝及失败记录，普通查询每次最多回传十行结果。请使用可信接口和演示数据，避免将本机端口暴露到公网。

## 会话与追踪

网页追踪写入 `reports/web-trace.jsonl`。`conv_id` 标识会话，`root_request_id` 标识一次用户提问，`parent_request_id` 对应直接委派方。主模型生成、规划和各 SQL 子任务分别有自己的 `request_id`。同一 SQL 任务的修订沿用编号，用 `candidate_id` 区分候选。主模型、规划和本机 SQL 分别使用 `main-v1`、`planner-v1`、`sql-local-v1` 提示版本。客户端声明与冻结配置冲突时停止。HTTP 返回的模型标识与请求不符也会终止，未返回标识时记录 `model_verified=false`。

[会话记忆](src/datapilot_agent/memory/session_memory.py) 在进程内分三层管理。每个用户独享一个 `ChatSession`。命令行 `/reset` 或 Python 的 `session.reset()` 会更换会话编号，同时重置以下三类记忆，保留已经脱敏的追踪记录。

| 记忆 | 范围 | 写入和释放规则 |
| --- | --- | --- |
| [ConversationMemory](src/datapilot_agent/memory/conversation_memory.py) | 每个会话最近 20 个完整轮次 | 根请求记录一次问题、回复和状态。重试与内部工具调用不增加轮次。失败轮次只保留通用回复。 |
| [BusinessMemory](src/datapilot_agent/memory/business_memory.py) | 每个会话一份已确认条件、一份待补充条件 | 记录指标、日期半开区间、比较方式、维度、单位、退款归属和字段来源。显式输入优先于继承值和默认值，每轮重新检查授权。查询成功后由根请求确认，失败、超时或拒绝保留上次成功主题。 |
| [ExecutionMemory](src/datapilot_agent/memory/execution_memory.py) | 一次根请求及其子任务 | 记录候选状态和分类错误。同一会话、根请求、快照、权限版本、资源身份和有效行数上限下，去除首尾空白后相同的 SQL 可复用成功或失败结果。交互入口在根请求退出时释放。 |

### 连续追问

以下两组示例分别从新会话开始。每行按箭头顺序输入问题。

| 输入 | 默认演示库中的预期行为 |
| --- | --- |
| 3月净销售额下降多少 → 2025年，和上月比 | 先追问年份和基准，补充后比较 2025 年 3 月与 2 月。2 月没有订单，提示缺少月份，不能把缺失当成零。 |
| 2025年3月净销售额 → 和上月比 → 改成退款金额 → 按百分比展示 | 沿用月份和比较方式，切换到按下单日归属的退款金额。缺少 2 月数据时不计算百分比。 |

输入“取消”可放弃待补充的问题。完整的新问题可切换主题。双模型模式中，能从已确认条件补全的追问、澄清和取消由本地业务链路处理，主模型调用次数可以为零。多指标规划不把最后一项子查询当作下一轮主题。

“和上月比”以已确定的目标月为准。单独问“上月净销售额”时，按业务时区（默认 `Asia/Shanghai`）在每个根请求开始时确定当天日期，所有子任务沿用该日期。可通过 `ChatSession(client, resource, reference_date=date(2025, 4, 15), timezone="Asia/Shanghai")` 注入参考日期（`from datetime import date`），此时上月为 2025 年 3 月。只提供“3 月”时仍需从上下文确定年份，否则会请求补充。当前实现按自然月处理，退款时间不在演示表中，不能按退款发生月统计。

在仓库根目录运行以下离线回归，使用模拟模型和临时 SQLite 数据库。

```powershell
conda run -n datapilot-agent python -X utf8 -m unittest tests.test_business_resolver tests.test_memory_integration tests.test_memory_isolation tests.test_memory_trace tests.test_conversation_memory tests.test_execution_memory -v
```

### 执行复用与追踪

连续两次输入同样的问题仍会发起两次独立查询。下表是[底层回放测试](tests/test_demo.py)，它刻意复用请求编号与同一份内存，验证缓存的作用范围。

| 请求顺序 | 会话 | 结果来源           | 累计查询次数 |
| -------- | ---- | ------------------ | -----------: |
| 第一次   | a    | 查询 SQLite 并缓存 |            1 |
| 第二次   | a    | 复用会话 a 的结果  |            1 |
| 第三次   | b    | 查询 SQLite 并缓存 |            2 |

[追踪器](src/datapilot_agent/tracer/tracer.py) 将离线演示和命令行问答两个入口的记录分别追加到 `reports/demo-trace.jsonl` 和 `reports/chat-trace.jsonl`。按 `trace_id` 分组，用 `parent_span_id` 还原父子关系。每次生成记录 `llm.generate`，缓存命中记作 `sql.cache`，不会再产生 `sql.execute`。日志不写入问题、SQL、查询结果和密钥。

`Tracer(max_pending=1000)` 按已完成 Span 数限制内存留存。空间不足时按完成顺序淘汰最早的整条链路，单条链路超限时整条丢弃。`dropped_traces` 和 `dropped_records` 分别累计因此丢弃的链路和 Span。执行缓存由业务根请求管理，根内委派可以复用缓存，业务根结束时释放。

`export()` 使用已配置的导出器，也可显式传入 JSONL 路径或导出器实例。JSONL 按规范化路径确认原始记录与汇总文件的写入，自定义导出器按实例确认。`flush()` 失败后只重试刷新。自定义导出器若完成外部写入后从 `export()` 抛错，需要按 `trace_id` 等稳定标识保证重复提交的幂等性。确认状态的留存期随待导出的链路结束。`release(target)` 导出并逐条释放该目标已确认的链路，`release()` 只清空已完成链路，即使配置了默认导出器。

运行和离线统计共用资源计数口径。编排和追踪共用异常分类，按超时、权限、探针阶段、结构化错误码及已知异常类型归因。统计保留结构化错误码，异常文本不会成为错误码。

### 离线排查一次请求

在仓库根目录激活 `datapilot-agent` 环境。下面的命令只读取本地日志，无需连接模型和数据库。

```bash
conda activate datapilot-agent
python -X utf8 scripts/trace.py list --limit 5
python -X utf8 scripts/trace.py list --conv-id <conv_id> --limit 10 --format text
python -X utf8 scripts/trace.py show --last
python -X utf8 scripts/trace.py show --last --format text
python -X utf8 scripts/trace.py show --trace-id <trace_id>
python -X utf8 scripts/trace.py stats --format text
python -X utf8 scripts/trace.py errors --format text
python -X utf8 scripts/trace.py show --last --file reports/demo-trace.jsonl
```

默认合并 `reports/` 下的 `chat-trace.jsonl`、`web-trace.jsonl` 和 `demo-trace.jsonl`，默认输出 JSON（适合脚本处理）；加 `--format text` 可切换为适合终端排查的表格、树形调用链与验证报告（支持放在子命令前后）。`list --conv-id <conv_id>` 可筛选同一会话下的所有链路。重复使用 `--file` 可选择多个文件。每条完成的链路在同目录的 `*-summary.jsonl` 中另存一行汇总。命令从原始阶段记录重新计算，按 `(trace_id, span_id)` 去重，跳过坏行、缺根、多根、断链和环。请使用项目生成的脱敏日志，避免在自定义标识中放入个人信息。

先从 `list` 复制编号替换 `<trace_id>`，用 `show` 查看终态、模型版本、风险标签和候选修订关系。根耗时 `end_to_end_ms` 包含排队。阶段耗时包含子阶段，`self_ms` 扣除直接子阶段覆盖的时间。按请求统计各类耗时的总量、均值和最近秩 P50、P95，`samples` 给出有效样本数。离线 Mock 的耗时不能代表真实模型服务。

| 指标 | 统计口径 |
|---|---|
| 模型与 Token | 主生成、重规划、SQL 生成分别计数，每次实际调用只计一次。仅当输入、输出用量都已报告才计入 `usage_reported_calls`。缺报时 `total_tokens` 为 `null`，已知部分见 `known_input_tokens`、`known_output_tokens`。 |
| 查库与修订 | 业务 SQL 按实际进入资源执行器的次数统计，包含进入后失败的调用。探针 SQL 和缓存命中单列。`retry_count` 统计第 2 次及后续实际 SQL 生成。 |
| 复查 | 策略选中计一次触发。探针通过或找到反例计一次完成。跳过、不适用和运行错误分别统计。一次复查可以执行多条探针 SQL。`revised_unverified` 表示修订结果未再次复查。 |
| 错误 | `errors` 按根请求区分已恢复（recovered）、带警告（warning）和终态失败或拒绝（terminal）。同一错误码沿父子节点传播只计一条链。 |

旧日志缺少 UTC 时，工具按文件修改时间和行序近似排序，优先展示有时间戳的新记录。旧版探针只记录汇总次数时保留该值，缺失的探针耗时和排队耗时不参加分位数计算。缺失的阶段明细无法还原，损坏的叶记录可能导致少计。

## 运行测试

在仓库根目录运行生命周期、非 SQL 角色、中间件、资源统计和固定回放专项测试。

```bash
conda run -n datapilot-agent python -X utf8 -m unittest tests.test_agent_lifecycle tests.test_non_sql_agent tests.test_core_framework tests.test_middleware tests.test_resource_stats tests.test_demo -v
```

只克隆本仓库即可运行下面的离线测试。它们覆盖会话隔离、月份追问、重试预算、分层追踪和两种模型协议。测试模拟模型响应，在临时 SQLite 数据库中执行查询，无需 API 密钥。

```bash
python -m pip install -e ".[test]"
python -X utf8 -m unittest tests.test_local tests.test_main_agent tests.test_web tests.test_team tests.test_session tests.test_tracer tests.test_chat -v
python -X utf8 -m unittest tests.test_demo.DemoTest.test_two_sessions -v
```

完整[测试集](tests/)还会检查异常响应拦截、重试次数和接口契约。请求、响应、错误的 JSON Schema 和固定样例保存在本仓库的 [contracts/v1](contracts/v1/)，无需克隆 DataPilot-RL。这份离线基线来自 DataPilot-RL 提交 `7b2c243`，用于检查 Agent 数据类和 Mock 回放是否符合 v1 约定。线上服务兼容性需另行联调。

```bash
python -X utf8 -m unittest tests.test_demo -v
python -X utf8 -m unittest discover -s tests -v
```

## 资源授权和本地工具

`ChatSession` 在初始化时注册并冻结资源，按用途分配业务库、Schema、独立探针和本地工具。默认演示配置允许 `month_offset`。复用上面的会话即可运行以下示例，无需模型调用或业务查询。

```python
out = session.invoke_tool("month_offset", {"month": "2025-01", "offset": -1})
print(out.data.value.month)  # 2024-12
print(session.last_state.resource_stats["date_tools"].handler_calls)  # 1
print(session.tracer.summaries[-1]["resources"])
```

月份格式为 YYYY-MM，偏移为 -1200 到 1200 的整数，结果年份须在 1 到 9999 之间。工具名或参数被拒绝时返回 `denied`，处理函数调用次数为零。自定义工具通过 `ToolResource.register(ToolSpec(...))` 注册可信、快速的本地函数，输入和输出使用标量字段的数据类。冻结后才可调用。同步工具在调用前后核对总预算，无法抢占任意阻塞函数。此入口供应用显式调用，不会扩展 MainAgent 对外发布的工具列表。

显式传入 `ResourcePolicy` 时默认不授权任何工具。例如只开放订单日期和月份偏移可使用以下配置。

```python
from datapilot_agent.resource import ResourcePolicy

policy = ResourcePolicy(allowed_columns={"orders": ("day",)},
                        allowed_tools={"month_offset"}, max_rows=20)
db = SQLiteResource(Path("data/demo.db"), policy=policy)
print(db.schema.tables())  # ['orders(day)']
```

SQL 资源必须接受 `timeout_seconds` 和 `max_rows`。业务库及探针受 2 秒、100 行和请求剩余时间约束。表与函数权限用于预检，字段授权由 SQLite 回调执行。默认保留 v1 提示和契约。客户端及会话显式选用以 `schema-v2` 结尾的提示版本时，SQL 请求的 rules 追加字段类型、单位和关联粒度描述。

追踪汇总的 `resources` 按业务库、探针和工具分别记录。预检拒绝没有驱动调用，授权回调拒绝已有驱动调用，合法空结果计成功，命中缓存只计逻辑请求和命中。旧版 sql_calls 与 probe_calls 仍保留原口径。
