"""在线请求使用的冻结配置。服务地址、凭据和离线评测配置不进入此模块。"""
from dataclasses import dataclass
import os
from pathlib import Path
from sys import float_info

import yaml


def _number(value, low, high, name):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"{name} 超出范围")


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model_version: str
    prompt_version: str
    timeout_seconds: float = 60.0

    def __post_init__(self):
        for name in ("provider", "model_version", "prompt_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} 不能为空")
        _number(self.timeout_seconds, 0, 600, "模型超时")
        if not self.timeout_seconds:
            raise ValueError("模型超时必须为正数")

    def require_within(self, limit, *, allow_identity_change=False):
        """校验模型配置和超时上限；跨角色可使用不同模型和提示模板。"""
        if self.timeout_seconds > limit.timeout_seconds:
            raise ValueError("模型超时超过上限")
        if not allow_identity_change and (self.provider, self.model_version, self.prompt_version) != (
            limit.provider, limit.model_version, limit.prompt_version
        ):
            raise ValueError("模型或提示版本不一致")


@dataclass(frozen=True)
class ExecutionConfig:
    dialect: str = "sqlite"
    max_attempts: int = 2
    sql_timeout: float = 2.0
    max_rows: int = 100
    read_only: bool = True

    def __post_init__(self):
        if self.dialect != "sqlite" or self.read_only is not True:
            raise ValueError("当前仅支持只读 sqlite")
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 3:
            raise ValueError("生成预算必须在 1 到 3 之间")
        if type(self.max_rows) is not int or not 1 <= self.max_rows <= 1000:
            raise ValueError("最大行数须为 1 到 1000 之间的整数")
        _number(self.sql_timeout, 0, 60, "SQL 超时")
        if not self.sql_timeout:
            raise ValueError("SQL 超时必须为正数")

    def require_within(self, limit):
        """校验 SQL 权限和执行上限，允许减少生成次数、执行时间与行数。"""
        if (self.dialect != limit.dialect or self.read_only != limit.read_only
                or self.max_attempts > limit.max_attempts or self.sql_timeout > limit.sql_timeout
                or self.max_rows > limit.max_rows):
            raise ValueError("SQL 执行配置超过限制")


@dataclass(frozen=True)
class VerificationConfig:
    strategy: str = "F"
    risk_threshold: float = .5
    probe_budget_ratio: float = .3
    seed: int | None = None

    def __post_init__(self):
        if self.strategy not in ("F", "H", "I"):
            raise ValueError("策略须为 F、H 或 I")
        _number(self.risk_threshold, 0, 1, "风险阈值")
        _number(self.probe_budget_ratio, 0, 1, "复查比例")
        if self.seed is not None and type(self.seed) is not int:
            raise ValueError("随机种子须为整数")


@dataclass(frozen=True)
class PersistenceConfig:
    """仅供本机 Web 使用。路径相对项目目录，不接受 HTTP 路径参数。"""
    enabled: bool = True
    database: str = "data/conversations.db"
    max_active_sessions: int = 32
    history_page_size: int = 20
    save_reports: bool = True

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.save_reports) is not bool:
            raise ValueError("历史开关必须是布尔值")
        if not isinstance(self.database, str) or not self.database.strip():
            raise ValueError("会话数据库路径无效")
        for n in (self.max_active_sessions, self.history_page_size):
            if type(n) is not int or not 1 <= n <= 500:
                raise ValueError("历史分页与活跃会话上限为 1 至 500")


@dataclass(frozen=True)
class OnlineConfig:
    model: ModelConfig
    execution: ExecutionConfig
    verification: VerificationConfig
    request_timeout: float = 120.0
    persistence: PersistenceConfig = PersistenceConfig()

    def __post_init__(self):
        _number(self.request_timeout, 0, float_info.max, "请求超时")
        if not self.request_timeout:
            raise ValueError("请求超时必须为正数")
        # 在线入口固定使用 SQLiteResource，启动时即拒绝资源无法执行的配置。
        if self.execution.sql_timeout > 2 or self.execution.max_rows > 100:
            raise ValueError("在线 SQLite 查询超时不得超过 2 秒，返回行数不得超过 100 行")


_DEFAULT_PATH = Path(__file__).resolve().parents[3] / "configs" / "default.yaml"
_SECTIONS = {
    "persistence": set(PersistenceConfig.__dataclass_fields__),
    "model_service": {"provider", "model_version", "prompt_version", "timeout_seconds"},
    "execution": {"dialect", "read_only", "max_attempts", "timeout_seconds", "max_rows"},
    "verification": {"strategy", "risk_threshold", "probe_budget_ratio", "seed"},
}
_TIMEOUTS = {"model_service": "llm_timeout", "execution": "sql_timeout"}
_KEYS = (set.union(*_SECTIONS.values()) - {"timeout_seconds"}) | set(_TIMEOUTS.values()) | {"request_timeout"}


class _ConfigLoader(yaml.SafeLoader):
    """拒绝重复键，避免较大的限制静默覆盖同文件中的较小值。"""

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError("在线 YAML 配置包含重复键")
        return result


def _read_yaml(path):
    if path is None and not _DEFAULT_PATH.exists():
        return {}  # 安装为 wheel 后仍可使用内置默认值。
    try:
        raw = yaml.load(Path(path or _DEFAULT_PATH).read_text(encoding="utf-8"), Loader=_ConfigLoader)
    except yaml.YAMLError:
        raise ValueError("在线 YAML 配置无效") from None
    if raw is None:
        return {}
    if not isinstance(raw, dict) or raw.keys() - _SECTIONS.keys() - {"request_timeout"}:
        raise ValueError("在线配置包含未知分组")
    values = {}
    if "request_timeout" in raw:
        values["request_timeout"] = raw["request_timeout"]
    for section, allowed in _SECTIONS.items():
        fields = raw.get(section, {})
        if not isinstance(fields, dict) or fields.keys() - allowed:
            raise ValueError(f"{section} 配置字段无效")
        for key, value in fields.items():
            values[_TIMEOUTS[section] if key == "timeout_seconds" else key] = value
    return values


def _parse(key, value):
    if not isinstance(value, str):
        return value
    try:
        if key in {"seed", "max_rows", "max_attempts"}:
            return int(value)
        if key in {"request_timeout", "llm_timeout", "sql_timeout", "risk_threshold", "probe_budget_ratio"}:
            return float(value)
        if key == "read_only":
            return value.strip().lower() == "true"
    except ValueError:
        raise ValueError(f"{key} 数值格式错误") from None
    return value.strip()


def load_config(path=None, *, env=None, **overrides) -> OnlineConfig:
    """按显式非 None 参数、环境、YAML、默认值解析在线配置。超时单位秒，非法配置抛 ValueError。"""
    if overrides.keys() - _KEYS:
        raise ValueError("未知在线配置参数")
    env = os.environ if env is None else env
    values = _read_yaml(path)

    def get(key, default, alias=None):
        value = overrides.get(key)
        if value is None:
            fallback = values.get(key, default)
            if alias:
                fallback = env.get(alias, fallback)
            value = env.get("DATAPILOT_" + key.upper(), fallback)
        return _parse(key, value)

    provider = get("provider", "mock", "LLM_PROVIDER")
    if not isinstance(provider, str):
        raise ValueError("provider 必须是字符串")
    provider = provider.lower()
    default_model = {"mock": "mock", "local": "sft-v3-e2"}.get(provider)
    version = get("model_version", default_model, provider.upper() + "_MODEL")
    if not version:
        raise ValueError(f"请在 .env 中填写 {provider.upper()}_MODEL")
    model = ModelConfig(provider, version, get("prompt_version", f"sql-{provider}-v1"), get("llm_timeout", 60.0))
    execution = ExecutionConfig(
        get("dialect", "sqlite"), get("max_attempts", 2), get("sql_timeout", 2.0),
        get("max_rows", 100), get("read_only", True),
    )
    verification = VerificationConfig(
        get("strategy", "F"), get("risk_threshold", .5), get("probe_budget_ratio", .3), get("seed", None),
    )
    return OnlineConfig(model, execution, verification, get("request_timeout", 120.0),
                        PersistenceConfig(**{k: overrides.get(k, values.get(k, v.default))
                                             for k, v in PersistenceConfig.__dataclass_fields__.items()}))
