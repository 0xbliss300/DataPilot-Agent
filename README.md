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

**同一个销售额问题在同一会话里问了两次，数据库需要查几次？换一个会话呢？**

DataPilot-Agent 由用户代理接收问题，SQL 分析智能体负责调用模型客户端、执行只读查询并返回表格。同一会话重复提交相同请求和 SQL 时，智能体可以直接复用查询结果。换到新会话后，智能体会重新查询。

目前可以在 CPU 上离线运行一个固定的退款案例，查看查询结果、数据库执行次数和请求耗时。演示使用模拟客户端回放预设 SQL，暂不支持自由提问或真实模型推理。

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
source=mock request_id=demo-001 executions=1
| 2025 年 3 月净销售额（分） |
| ---: |
| 13500 |
```

`executions=1` 表示本次运行实际查询了一次 SQLite。每次启动脚本都会创建新的会话记忆。

### 运行测试

在仓库根目录安装测试依赖，先用一个本地测试验证会话隔离。

```bash
python -m pip install -e ".[test]"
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
│   ├── core/                 # 智能体基类、上下文、消息与中间件
│   ├── agents/               # 用户代理与 SQL 分析智能体
│   ├── action/               # 查询执行与表格渲染
│   ├── resource/             # SQLite 演示数据与只读访问
│   ├── memory/               # 会话历史与查询结果缓存
│   ├── tracer/               # 请求耗时记录与 JSONL 导出
│   ├── llm/                  # 请求、响应定义与模拟客户端
│   ├── policy_client.py      # 客户端选择，目前仅支持 mock
│   └── verification/         # 风险评分与复查策略（规划中）
├── scripts/
│   ├── init_demo_db.py       # 初始化演示数据库
│   ├── demo.py               # 运行固定查询
│   └── run_eval.py           # 批量评测入口（待实现）
├── data/                     # 本地 SQLite 演示库
├── reports/                  # 本地运行生成的追踪记录
├── tests/                    # 单元测试与演示回归测试
├── pyproject.toml            # Python 包与依赖
└── README.md
```

## 工作原理

```mermaid
flowchart LR
    A[用户代理] --> B[SQL 分析智能体]
    B --> C[模拟客户端返回 SQL]
    C --> D[校验响应]
    D --> E{命中缓存？}
    E -->|是| F[检查结果列数]
    E -->|否| G[SQLite 只读查询]
    G --> H[缓存结果]
    H --> F
    F -->|通过| I[返回表格]
```

**执行前检查请求和响应。** [中间件](src/datapilot_agent/core/middleware.py)核对请求编号、模型版本和生成状态。响应被截断、请求编号不匹配或 SQL 为空时，流程会在访问数据库前停止。

**限制数据库访问。** [SQLite 资源](src/datapilot_agent/resource/sqlite_db.py)以 `mode=ro` 打开数据库，只接受与预设 SQL 完全一致的查询。即使只改动空格，也会被拒绝。

**检查结果再展示。** [SQL 分析智能体](src/datapilot_agent/agents/sql_analyst.py)要求结果只有一列，通过后由[渲染器](src/datapilot_agent/action/render_action.py)生成 Markdown 表格。列数检查只能验证结果形状，金额是否正确由[回归测试](tests/test_demo.py)核对。

## 会话与追踪

[会话记忆](src/datapilot_agent/memory/session_memory.py)用会话编号、请求编号和 SQL 共同标识一份结果。[双会话测试](tests/test_demo.py)在同一进程中连续提交三次相同请求，数据库总共执行 **两次**。

| 请求顺序 | 会话 | 结果来源           | 累计查询次数 |
| -------- | ---- | ------------------ | -----------: |
| 第一次   | a    | 查询 SQLite 并缓存 |            1 |
| 第二次   | a    | 复用会话 a 的结果  |            1 |
| 第三次   | b    | 查询 SQLite 并缓存 |            2 |

缓存命中时仍会记录本次尝试。演示脚本将[追踪记录](src/datapilot_agent/tracer/tracer.py)追加到 `reports/demo-trace.jsonl`，每行包含请求编号、来源、阶段、成功标记和耗时，不写入问题原文、SQL 或查询结果。

<details>
<summary>查看最近一次演示的追踪记录</summary>

```bash
python -X utf8 -c "from pathlib import Path; print(Path('reports/demo-trace.jsonl').read_text(encoding='utf8').splitlines()[-1])"
```

`elapsed_ms` 表示整次尝试的耗时，包含客户端调用、查询或缓存读取、结果检查与渲染。

</details>

## 开发路线

| 阶段               | 状态   | 目标                                                   |
| ------------------ | ------ | ------------------------------------------------------ |
| 离线演示           | 已完成 | 用固定退款案例跑通请求校验、只读查询和表格输出         |
| 会话与追踪         | 已完成 | 隔离会话历史与缓存，记录每次尝试的状态和耗时           |
| 模型接入与执行控制 | 计划中 | 接入真实 SQL 生成服务，支持通用 SQL 校验与数据访问控制 |
| 业务澄清与复查     | 计划中 | 澄清含糊的统计口径，对高风险查询使用合成数据复查       |
| 批量评测           | 计划中 | 比较不同模型、重试次数和复查策略对查询结果的影响       |

[实验配置](configs/study.yaml)已列出 A 至 I 九组对照方案，包括每次请求的最大尝试次数、风险阈值和复查预算。批量评测尚未运行。
