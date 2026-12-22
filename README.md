<h1 align="center">DataPilot-Agent</h1>

<p align="center"><strong>面向电商数据分析的 Text-to-SQL 多智能体框架</strong></p>

<p align="center">
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+" /></a>
  <a href="src/datapilot_agent/resource/sqlite_db.py"><img src="https://img.shields.io/badge/SQLite-read--only-003B57?logo=sqlite&logoColor=white" alt="SQLite 只读执行" /></a>
  <a href="scripts/demo.py"><img src="https://img.shields.io/badge/Demo-offline-6554C0" alt="离线演示" /></a>
</p>

<p align="center">
  <a href="#查询演示">查询演示</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#项目结构">项目结构</a> ·
  <a href="#工作原理">工作原理</a> ·
  <a href="#会话与追踪">会话与追踪</a> ·
  <a href="#开发路线">开发路线</a>
</p>

**先问“2025 年 3 月净销售额是多少？”，再问“那 4 月呢？”**

[ChatSession](src/datapilot_agent/qa.py) 为每次提问创建独立请求，保留同一会话的月份话题。[AgentTeam](src/datapilot_agent/core/team.py) 统一控制模型生成、只读查询和错误修复。演示库中两个月的净销售额分别为 135 元和 70 元。

可以用 OpenAI 或 Anthropic 兼容接口对订单和退款数据自由提问，也可以离线运行固定案例。

## 查询演示

> 2025 年 3 月净销售额是多少？

演示按下单月统计，扣除这些订单的全部成功退款。样例库里有三笔订单，其中一笔在 4 月 1 日下单，因此只计入前两笔。

| 下单日期       | 实付（分） | 成功退款（分） | 计入 3 月净销售额（分） |
| -------------- | ---------: | -------------: | ----------------------: |
| 2025-03-01     |     10,000 |    1,000 + 500 |                   8,500 |
| 2025-03-10     |      5,000 |              0 |                   5,000 |
| 2025-04-01     |      7,000 |              0 |                       0 |
| **合计** |            |                |        **13,500** |

第一笔订单分两次退款。查询先按订单汇总退款，再关联订单表，这样实付金额只计算一次。最终净销售额为 **135 元**。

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

## 快速开始

### 在 CPU 上运行离线演示

使用 Python 3.11 和 Conda，无需模型权重、GPU 或 API 密钥。已有项目和已安装依赖的环境时，在仓库根目录运行最后一行即可。

```bash
git clone https://github.com/0xbliss300/DataPilot-Agent.git
cd DataPilot-Agent
conda create -n datapilot-agent python=3.11 -y
conda activate datapilot-agent
python -m pip install -e .
python -X utf8 scripts/demo.py
```

首次运行会创建 `data/demo.db`，后续运行复用已有数据库。使用默认样例数据时，终端输出如下。

```text
provider=mock max_attempts=1 sql_timeout=2s max_rows=100
source=mock request_id=demo-001 executions=1
| 2025 年 3 月净销售额（分） |
| ---: |
| 13500 |
```

`executions=1` 表示本次运行实际查询了一次 SQLite。每次启动脚本都会创建新的会话记忆。

### 用模型提问

在项目根目录安装依赖。首次使用时如缺少 `.env`，从 [.env.example](.env.example) 复制。仅编辑本地 `.env`，系统同名环境变量优先。

| 协议 | LLM_PROVIDER | 所需密钥 | 可选调整 |
| --- | --- | --- | --- |
| OpenAI Chat Completions | openai | OPENAI_API_KEY | OPENAI_MODEL、OPENAI_BASE_URL |
| Anthropic Messages | anthropic | ANTHROPIC_API_KEY | ANTHROPIC_MODEL、ANTHROPIC_BASE_URL |

兼容服务按协议选择一行，填写服务商提供的模型名和 API 根地址（通常含 /v1）。客户端自动追加 /chat/completions 或 /messages。仅使用可信地址，密钥会发送到该地址。

```powershell
python -m pip install -e .
python -X utf8 scripts/chat.py "按月统计订单数和净销售额，单位为元"
python -X utf8 scripts/chat.py
```

在同一窗口中依次输入以下内容。前两轮应分别得到 13500 分和 7000 分。第三行重置会话，再问 4 月时应提示补充年份和指标，且不调用模型。

```text
2025 年 3 月净销售额是多少，单位分？
那 4 月呢？
/reset
那 4 月呢？
exit
```

当前仅支持明确年月和常见电商指标后的简短月份追问。程序替换上一条成功问题中的年月，并将补全后的问题发送给模型。不会附上原始查询结果。复杂比较、相对日期和跨话题澄清尚未实现。单题命令每次使用独立会话。实际模型可能误解业务口径，请对照样例核验。

| 入口 | 最多生成次数（含首次） | SQLite 时限 | 最大行数 |
|---|---:|---:|---:|
| scripts/demo.py | 1 | 2 秒 | 100 |
| scripts/chat.py | 2 | 2 秒 | 100 |

启动时显示实际配置。当前 CLI 没有加载 configs/default.yaml，模型连接通过 .env 或系统环境变量配置。

请求会发送问题、表结构和业务规则。部分 SQL 错误会触发一次修复，附带前次 SQL 和错误提示，可能额外计费。结果表格在本地生成。离线演示始终使用固定样例。

### 运行测试

只克隆本仓库即可运行下面的离线测试。它们覆盖会话隔离、月份追问、重试预算、分层追踪和两种模型协议。测试模拟模型响应，在临时 SQLite 数据库中执行查询，无需 API Key。

```bash
python -m pip install -e ".[test]"
python -X utf8 -m unittest tests.test_team tests.test_session tests.test_tracer tests.test_chat -v
python -X utf8 -m unittest tests.test_demo.DemoTest.test_two_sessions -v
```

完整[测试集](tests/)还会检查异常响应拦截、重试次数和接口契约。其中 `test_contract` 需要同级目录 `../DataPilot-RL/contracts/v1/` 下的 JSON Schema 与样例文件。准备好文件后运行以下命令。

```bash
python -X utf8 -m unittest discover -s tests -v
```

## 项目结构

```text
DataPilot-Agent/
├── configs/                  # 运行配置与对照实验设计
├── src/datapilot_agent/
│   ├── core/                 # Team 编排、RunState、上下文与中间件
│   ├── agents/               # 用户代理与 SQL 分析智能体
│   ├── action/               # 查询执行与表格渲染
│   ├── resource/             # SQLite 演示数据与只读访问
│   ├── memory/               # 会话历史与查询结果缓存
│   ├── tracer/               # 请求耗时记录与 JSONL 导出
│   ├── llm/                  # Mock、OpenAI、Anthropic 和生成契约
│   ├── qa.py                 # 单题入口与交互会话装配
│   ├── policy_client.py      # 客户端选择，目前仅支持 mock
│   └── verification/         # 风险评分与复查策略（规划中）
├── scripts/
│   ├── init_demo_db.py       # 初始化演示数据库
│   ├── chat.py               # 在线问答
│   ├── demo.py               # 运行固定查询
│   └── run_eval.py           # 批量评测入口（待实现）
├── data/                     # 本地 SQLite 演示库
├── reports/                  # 本地运行生成的追踪记录
├── tests/                    # 单元测试与演示回归测试
├── pyproject.toml            # Python 包与依赖
└── README.md
```

## 工作原理

![ChatSession 交给 Team 解析月份，生成并校验 SQL，命中缓存或只读执行后检查结果，再渲染或修复。](docs/query-flow.svg)

**生成与修复。** 每次请求独享 [RunState](src/datapilot_agent/core/state.py)。字段或语法错误可携带上一条 SQL 和固定错误提示重新生成。重复候选命中失败缓存时立即停止。越权、未知表、超时和结果超限直接终止。当前角色为 UserProxy 和 SQLAnalyst，澄清与复查角色仍在规划中。

**执行前检查请求和响应。** [中间件](src/datapilot_agent/core/middleware.py)核对请求编号、模型版本和生成状态。响应被截断、请求编号不匹配或 SQL 为空时，流程会在访问数据库前停止。

**限制数据库访问。** [SQLite 资源](src/datapilot_agent/resource/sqlite_db.py)以 `mode=ro` 打开数据库，通过 SQLite 授权回调限制读表、列和函数，设置执行时限和 100 行上限。

**检查结果再展示。** [SQL 分析智能体](src/datapilot_agent/agents/sql_analyst.py)支持多列和空结果，由渲染器生成 Markdown 表格。

## 会话与追踪

[会话记忆](src/datapilot_agent/memory/session_memory.py) 按会话、请求、快照、权限版本和去除首尾空白的 SQL 缓存成功与失败结果。交互入口每轮结束后释放缓存，保留最多 40 条消息。连续两次输入同样的问题仍会发起两次独立查询。下表是[底层回放测试](tests/test_demo.py)，它刻意复用请求编号与同一份内存，验证缓存的作用范围。

| 请求顺序 | 会话 | 结果来源           | 累计查询次数 |
| -------- | ---- | ------------------ | -----------: |
| 第一次   | a    | 查询 SQLite 并缓存 |            1 |
| 第二次   | a    | 复用会话 a 的结果  |            1 |
| 第三次   | b    | 查询 SQLite 并缓存 |            2 |

[追踪器](src/datapilot_agent/tracer/tracer.py) 将两个入口的记录分别追加到 `reports/demo-trace.jsonl` 和 `reports/chat-trace.jsonl`。按 `trace_id` 分组，用 `parent_span_id` 还原父子关系。每次生成记录 `llm.generate`，缓存命中记作 `sql.cache`，不会再产生 `sql.execute`。日志不写入问题、SQL、查询结果和密钥。

<details>
<summary>查看最近一次演示的追踪记录</summary>

```bash
python -X utf8 -c "from pathlib import Path; print(Path('reports/demo-trace.jsonl').read_text(encoding='utf8').splitlines()[-1])"
```

最后一行是 request 根记录。elapsed_ms 表示整次请求的耗时，包含子阶段。llm_calls 为生成调用次数，sql_calls 为进入资源执行器的次数（含被拒绝与失败的调用），cache_hits 为缓存命中数。SQLiteResource.executions 单独统计驱动 execute 成功返回的次数。

</details>

## 开发路线

| 阶段               | 状态   | 目标                                                   |
| ------------------ | ------ | ------------------------------------------------------ |
| 离线演示           | 已完成 | 用固定退款案例跑通请求校验、只读查询和表格输出         |
| 会话与追踪         | 已完成 | 支持月份追问、会话重置、失败去重和分阶段追踪           |
| 模型接入与执行控制 | 已实现，待实测 | 两种协议的离线测试通过，真实服务需配置密钥验证 |
| 业务澄清与复查     | 计划中 | 澄清含糊的统计口径，对高风险查询使用合成数据复查       |
| 批量评测           | 计划中 | 比较不同模型、重试次数和复查策略对查询结果的影响       |

[实验配置](configs/study.yaml)已列出 A 至 I 九组对照方案，包括每次请求的最大尝试次数、风险阈值和复查预算。批量评测尚未运行。
