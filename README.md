# DataPilot-Agent

面向电商分析的轻量自研 Multi-Agent Text-to-SQL 应用框架，参考 [DB-GPT](https://github.com/eosphoros-ai/DB-GPT) 的分层设计（Multi-Agent 编排 / Action / Resource / Memory / Context / Tracer），与 [DataPilot-RL](https://github.com/0xbliss300/DataPilot-RL)（vLLM / FastAPI 推理服务）配合使用。

- **DataPilot-RL**：负责题库、多快照 GRPO 强化学习训练与 SQL 推理服务。
- **DataPilot-Agent**：负责业务口径澄清、数据访问控制、模型调用、SQLite 只读执行、风险评分与合成探针选择性复查、表格与解释输出及脱敏链路追踪。

## 目录结构

```text
DataPilot-Agent/
├── README.md
├── pyproject.toml
├── .gitignore
├── configs/
│   ├── default.yaml                  # 默认运行配置（模型模式、只读限制、策略 F/H/I）
│   └── study.yaml                    # 评测配置（A~I 九组矩阵、阈值、预算与种子）
├── src/datapilot_agent/
│   ├── core/                         # Multi-Agent 核心抽象（Context/Message/Agent/ConversableAgent/Team）
│   ├── action/                       # 原子动作（Base/Clarify/SQL/Verify/Render）
│   ├── resource/                     # 资源层（Base/SQLiteResource/Tool）
│   ├── memory/                       # 会话记忆与候选结果缓存（按 conv_id 隔离）
│   ├── tracer/                       # 全链路脱敏 Span 追踪与指标统计
│   ├── llm/                          # 统一模型客户端（contracts/Mock/DataPilot-RL HTTP/vLLM）
│   ├── verification/                 # 研究核心（risk 风险评分 / probe 合成探针 / policy 策略）
│   └── agents/                       # 角色实现（UserProxy/Clarifier/SQLAnalyst/Verifier）
├── scripts/
│   ├── init_demo_db.py               # 初始化电商演示 SQLite 数据库
│   ├── demo.py                       # 单次 / 交互式演示入口
│   └── run_eval.py                   # 批量回放与 A~I 九组对照评测入口
├── data/                             # 本地演示库与合成探针快照（.db 不提交 Git）
├── reports/                          # 脱敏轨迹 JSONL、serving parity 与评测汇总
└── tests/                            # 单元测试与集成回归测试
```

## 快速开始

```cmd
conda activate datapilot-agent
python -m pip install --no-build-isolation --no-deps -e .
python -X utf8 -m unittest discover -s tests -v
```
