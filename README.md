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
  <a href="#会话与追踪">会话与追踪</a> ·
  <a href="#运行测试">运行测试</a>
</p>

DataPilot-Agent 将自然语言问题转换为 SQL，在只读 SQLite 中查询订单和退款，返回表格或两个月的经营对比。模型负责生成候选 SQL，程序负责权限检查、执行、重试和月度结果核对。

想先验证环境，可以直接[运行离线演示](#本地部署)。要查询自己的问题，请[配置 SQL 模型](#接入模型)。

## Agent 设计

### 整体架构与调用流程

> 图中包含开发中的主模型调度、多月规划和两月核对。当前仓库可运行离线演示，也可通过 OpenAI 或 Anthropic 协议使用命令行问答。

![DataPilot-Agent 整体架构。主模型可直接委派查询或由 PlannerAgent 拆分任务，命令行直接进入 ChatSession。两条路径共用澄清、SQL 生成、只读执行和结果核对流程。](docs/agent-architecture.svg)

[查看大图](docs/agent-architecture.svg) · 实线表示调用或处理顺序，橙色虚线表示 SQL 修复。结果沿调用路径返回。

- **直接问答**时，命令行或 Python 代码通过 `ChatSession` 提交问题，跳过主模型调度。
- **主模型调度**时，`MainAgent` 可直接回答或请求澄清。需要查数时，单项查询和两月对比交给 `SalesTool`，多月分析先由 `PlannerAgent` 按指标拆解，再逐项调用同一个工具。

例如，查询“2024 年上半年哪个月净销售额最高，同时看看订单数”时，主模型给出起止月份和两项指标。`PlannerAgent` 分别查询每月净销售额和订单数，检查月份是否齐全，再找出净销售额最高的月份及对应订单数。若某项结果缺少月份，规划器保留已完成的指标，只为缺失的那一项调整查询方式。

### 一次查询如何执行

[ChatSession](src/datapilot_agent/qa.py) 为每个问题创建请求，由 `UserProxyAgent` 转交给 `SQLAnalystAgent`。[AgentTeam](src/datapilot_agent/core/team.py) 用独立的 `RunState` 记录本次请求的生成次数、查库次数、缓存命中和停止原因。

![SQL 专家处理查询、执行校验和有限重试的流程](docs/query-flow.svg)

| 阶段 | 组件 | 处理方式 |
| --- | --- | --- |
| 明确问题 | [ClarifierAgent](src/datapilot_agent/agents/clarifier.py) | 按规则识别越权请求、缺失的数据和需要补充的比较条件。会话记忆负责补全简短的月份追问。 |
| 生成 SQL | [SQLAnalystAgent](src/datapilot_agent/agents/sql_analyst.py) | 将问题、授权表结构和业务口径交给模型。中间件检查请求编号、模型版本和生成状态，拦截空 SQL 和截断响应。 |
| 执行查询 | [SQLAction](src/datapilot_agent/action/sql_action.py) | 先查缓存，再通过 [SQLiteResource](src/datapilot_agent/resource/sqlite_db.py) 执行单条只读查询。数据库按表、列和函数授权，默认限时 2 秒，最多返回 100 行。 |
| 返回结果 | [RenderAction](src/datapilot_agent/action/render_action.py) | 普通查询通过检查后输出 Markdown 表格，空结果正常返回。指定的两月对比另有验证步骤。 |

**修复预算**包含首次生成。离线演示只生成一次，命令行问答最多生成两次。遇到可修复的字段或语法错误时，模型会收到上次 SQL 和错误提示。相同 SQL 再次出现相同错误时停止重试。权限拒绝、超时和结果超限直接终止查询。

### 两月对比如何核对（开发中）

例如，先问“净销售额下降多少？”，再补充“2025年4月比3月，按百分比”。[月度查询](src/datapilot_agent/action/clarify_action.py) 先让模型生成 SQL，再执行固定口径的查询。[VerifierAgent](src/datapilot_agent/agents/verifier.py) 核对月份、列数和各项整数值。结果一致时采用模型结果，结果不一致或可修复错误耗尽预算时采用固定查询结果。程序根据核对后的数值计算变化。

| 演示库指标 | 2025 年 3 月 | 2025 年 4 月 |
| --- | ---: | ---: |
| 订单数 | 2 | 1 |
| 实付金额 | 150 元 | 70 元 |
| 退款金额 | 15 元 | 0 元 |
| 净销售额 | 135 元 | 70 元 |

**净销售额下降 65 元（48.15%）。** 订单少了 1 单，平均每单实付从 75 元降至 70 元，实付总额减少 80 元。退款减少 15 元，抵消了部分降幅。仅凭这三笔订单无法判断订单量下降的原因。

这项核对只覆盖能识别的两月查询，普通 SQL 即使执行成功，也可能选错统计口径。

### 可选的主模型调度

`MainAgent` 可以直接回答、请求澄清，或通过 `MainClient` 选择工具。主模型需要支持工具调用，命令行问答可独立运行。

| 工具 | 输入 | 用途 |
| --- | --- | --- |
| `query_sales` | `question`，一条完整的自然语言问题 | 查询单项指标，或将复杂问题拆成多个子查询 |
| `compare_months` | `target` 和 `baseline`，格式为 `YYYY-MM` | 对比两个完整自然月的全库订单数、实付、退款和净销售额 |
| `plan_monthly` | `start`、`end`（含首尾月）和 `steps` | `PlannerAgent` 按计划逐项查询各月的净销售额、订单数、退款或实付，最多选择四项 |

普通查询每轮最多调用四次工具，重复子问题会提前停止，同轮相同 SQL 可复用结果。工具调用次数、生成 SQL 的次数和查库次数分别统计。比如一次月度对比可能只生成一条 SQL，却需要查库两次。

## 项目结构

```text
DataPilot-Agent/
├── configs/                  # 运行配置与对照实验设计
├── src/datapilot_agent/
│   ├── core/                 # Team 编排、RunState、上下文与中间件
│   ├── agents/               # MainAgent、用户代理、澄清与 SQL 分析
│   ├── action/               # 查询执行与表格渲染
│   ├── resource/             # SQLite 演示数据与只读访问
│   ├── memory/               # 会话历史与查询结果缓存
│   ├── tracer/               # 请求耗时记录与 JSONL 导出
│   ├── llm/                  # Mock、本地模型、OpenAI、Anthropic 和生成契约
│   └── qa.py                 # ChatSession 与单题入口
├── scripts/
│   ├── init_demo_db.py       # 初始化演示数据库
│   ├── chat.py               # 单模型命令行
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

脚本使用固定的 Mock 响应，不读取模型配置。首次运行会创建 `data/demo.db`，包含三笔订单和两条退款记录。后续运行复用已有数据库。使用默认样例数据时，终端输出如下。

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

### 本机 SQL 模型（开发中）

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

| `LLM_PROVIDER` | 协议 | 在 `.env` 中填写 |
| --- | --- | --- |
| `openai` | Chat Completions | `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` |
| `anthropic` | Messages | `ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL`、`ANTHROPIC_API_KEY` |

远程地址须使用 HTTPS。填写 API 根地址（通常含 `/v1`），客户端会追加 `/chat/completions` 或 `/messages`。请只使用可信服务，密钥保存在本机。模型会收到问题、表结构和业务规则，修复时还会收到上次 SQL 和错误提示。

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

## 会话与追踪

[会话记忆](src/datapilot_agent/memory/session_memory.py) 按会话、请求、快照、权限版本和去除首尾空白的 SQL 缓存成功与失败结果。交互入口每轮结束后释放缓存，保留最多 40 条消息。连续两次输入同样的问题仍会发起两次独立查询。下表是[底层回放测试](tests/test_demo.py)，它刻意复用请求编号与同一份内存，验证缓存的作用范围。

| 请求顺序 | 会话 | 结果来源           | 累计查询次数 |
| -------- | ---- | ------------------ | -----------: |
| 第一次   | a    | 查询 SQLite 并缓存 |            1 |
| 第二次   | a    | 复用会话 a 的结果  |            1 |
| 第三次   | b    | 查询 SQLite 并缓存 |            2 |

[追踪器](src/datapilot_agent/tracer/tracer.py) 将离线演示和命令行问答两个入口的记录分别追加到 `reports/demo-trace.jsonl` 和 `reports/chat-trace.jsonl`。按 `trace_id` 分组，用 `parent_span_id` 还原父子关系。每次生成记录 `llm.generate`，缓存命中记作 `sql.cache`，不会再产生 `sql.execute`。日志不写入问题、SQL、查询结果和密钥。

<details>
<summary>查看最近一次演示的追踪记录</summary>

```bash
python -X utf8 -c "from pathlib import Path; print(Path('reports/demo-trace.jsonl').read_text(encoding='utf8').splitlines()[-1])"
```

最后一行是 request 根记录。elapsed_ms 表示整次请求的耗时，包含子阶段。llm_calls 为生成调用次数，sql_calls 为进入资源执行器的次数（含被拒绝与失败的调用），cache_hits 为缓存命中数。SQLiteResource.executions 单独统计驱动 execute 成功返回的次数。

</details>

## 运行测试

只克隆本仓库即可运行下面的离线测试。它们覆盖会话隔离、月份追问、重试预算、分层追踪和两种模型协议。测试模拟模型响应，在临时 SQLite 数据库中执行查询，无需 API 密钥。

```bash
python -m pip install -e ".[test]"
python -X utf8 -m unittest tests.test_team tests.test_session tests.test_tracer tests.test_chat -v
python -X utf8 -m unittest tests.test_demo.DemoTest.test_two_sessions -v
```

完整[测试集](tests/)还会检查异常响应拦截、重试次数和接口契约。其中 `test_contract` 需要同级目录 `../DataPilot-RL/contracts/v1/` 下的 JSON Schema 与样例文件。准备好文件后运行以下命令。

```bash
python -X utf8 -m unittest discover -s tests -v
```
