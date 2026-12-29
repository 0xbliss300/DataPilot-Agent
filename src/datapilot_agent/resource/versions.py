"""上下文版本只发布不透明标签，不发布资源地址或传入版本原文。"""
import hmac
import json
from secrets import token_bytes

_LABEL_KEY = token_bytes(32)


def version_label(kind, *parts):
    """同进程内可比较，日志持有者无法从标签猜测资源路径或版本。"""
    encoded = json.dumps([kind, *parts], sort_keys=True, separators=(",", ":")).encode()
    return f"{kind}-{hmac.digest(_LABEL_KEY, encoded, 'sha256').hex()}"


def _policy_fields(policy):
    return (sorted(policy.allowed_tables), dict(policy.allowed_columns), sorted(policy.allowed_functions),
            sorted(policy.allowed_tools), policy.max_rows, float(policy.timeout_seconds), policy.read_only)


def permission_version(sql, schema, probe, tools, execution, scope, *, label=version_label):
    """以实际角色资源及会话限制绑定授权，未知策略按会话隔离。"""
    sql_fields = _policy_fields(sql) if sql is not None else scope
    probe_fields = _policy_fields(probe.policy) if probe is not None else None
    return label("perm", sql_fields, dict(schema.allowed_columns()), schema.info.version,
                         probe_fields, sorted(tools.list_tools()), execution.max_rows,
                         float(execution.sql_timeout))
