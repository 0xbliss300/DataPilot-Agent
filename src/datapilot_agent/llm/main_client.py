"""MainAgent 专用的 OpenAI 兼容 Chat Completions 协议。"""
import json
import re
import os

import httpx
from dotenv import dotenv_values

from .errors import ModelServiceError

from .chat import ChatClient, ModelIdentity


TOOL = {
    "type": "function",
    "function": {
        "name": "query_sales",
        "description": "交给本机 SQL 专家查询订单与退款。输入单个、独立完整的中文数据问题，禁止传 SQL。",
        "parameters": {
            "type": "object",
            "properties": {"question": {"type": "string", "description": "含时间范围与指标的中文问题"}},
            "required": ["question"],
            "additionalProperties": False,
        },
    },
}


COMPARE = dict(type="function", function=dict(
    name="compare_months",
    description="一次查询两个完整月份的订单数、实付、退款、净销售额并分析变化。无其他过滤条件时单独调用。",
    parameters=dict(type="object", required=["target", "baseline"], additionalProperties=False,
                    properties={k: dict(type="string", description="YYYY-MM") for k in ("target", "baseline")})))


PLAN = dict(type="function", function=dict(
    name="plan_monthly", description="多月全库经营分析与月度极值比较。自主选择需要的指标和执行顺序，每步一个指标。仅单独调用。",
    parameters=dict(type="object", required=["start", "end", "steps"], additionalProperties=False,
                    properties=dict(start=dict(type="string", description="首月 YYYY-MM"),
                                    end=dict(type="string", description="末月 YYYY-MM，含当月"),
                                    steps=dict(type="array", items=dict(type="string",
                                        enum=["net", "orders", "refunds", "paid"]), minItems=1, maxItems=4)))))


class MainClient(ModelIdentity):
    prompt_version = "main-v1"

    def __init__(self, path, transport=None):
        super().__init__()
        # 复用已有的 URL 和密钥校验，不改变 SQL 模型的 provider。
        config = {**dotenv_values(path, interpolate=False), **os.environ}
        self.model = (config.get("OPENAI_MODEL") or "").strip()
        key = (config.get("OPENAI_API_KEY") or "").strip()
        base = (config.get("OPENAI_BASE_URL") or "").strip()
        if not self.model or not base or not key or not key.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise ValueError("请在 .env 配置 OPENAI_BASE_URL、OPENAI_MODEL 和 OPENAI_API_KEY")
        self.api = ChatClient("openai", self.model, base, key, transport)
        self.provider = "openai"
        self.last_usage: tuple[int | None, int | None] = (None, None)

    def complete(self, messages, *, tools=True, timeout=60):
        """返回助手消息和经白名单校验的调用列表。服务端错误正文不进入网页。"""
        self.last_usage = (None, None)
        self._verified.set(False)
        body = dict(model=self.model, messages=messages)
        if tools:
            body.update(tools=[PLAN, COMPARE, TOOL], tool_choice="auto")
        try:
            with httpx.Client(timeout=timeout, transport=self.api.transport, trust_env=False) as http:
                res = http.post(self.api.base + "/chat/completions", json=body,
                                headers={"Authorization": "Bearer " + self.api.key})
                res.raise_for_status()
            payload = res.json()
            self._check_identity(payload, body["model"])
            usage = payload.get("usage") if isinstance(payload, dict) else None
            if isinstance(usage, dict):
                in_tok = usage.get("prompt_tokens", usage.get("input_tokens"))
                out_tok = usage.get("completion_tokens", usage.get("output_tokens"))
                self.last_usage = (
                    in_tok if type(in_tok) is int else None,
                    out_tok if type(out_tok) is int else None,
                )
            choice = payload["choices"][0]
            raw = choice["message"]
            text = raw.get("content") or ""
            calls = raw.get("tool_calls") or []
            if not isinstance(text, str) or not isinstance(calls, list) or raw.get("role") != "assistant":
                raise ValueError
            if not calls:
                if choice["finish_reason"] != "stop" or not text.strip():
                    raise ValueError
                return dict(role="assistant", content=text.strip()), []
            if not tools or choice["finish_reason"] != "tool_calls" or len(calls) > 4:
                raise ValueError
            parsed, clean = [], []
            for call in calls:
                function, cid = call["function"], call["id"]
                if (call["type"] != "function" or function["name"] not in ("query_sales", "compare_months", "plan_monthly")
                        or not isinstance(cid, str) or not cid or any(cid == old for old, _ in parsed)):
                    raise ValueError
                args = json.loads(function["arguments"])
                if not isinstance(args, dict):
                    raise ValueError
                if function["name"] == "plan_monthly":
                    if len(calls) != 1:
                        raise ValueError
                    return dict(role="assistant", content=None), [(cid, args)]
                if function["name"] == "compare_months":
                    if (len(calls) != 1 or set(args) != {"target", "baseline"} or
                            not all(re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", v) for v in args.values())):
                        raise ValueError
                    months = [args[k].replace("-", "年") + "月" for k in ("target", "baseline")]
                    question = "比".join(months) + "订单退款净销售额汇总"
                elif set(args) == {"question"} and not str(args["question"]).endswith("订单退款净销售额汇总"):
                    question = args["question"]
                else:
                    raise ValueError
                if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1000:
                    raise ValueError
                parsed.append((cid, question.strip()))
                clean.append(dict(id=cid, type="function", function=dict(
                    name=function["name"], arguments=function["arguments"])))
            return dict(role="assistant", content=text or None, tool_calls=clean), parsed
        except httpx.TimeoutException:
            raise TimeoutError("主模型调用超时") from None
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (408, 504):
                raise TimeoutError("主模型服务超时") from None
            raise ModelServiceError("MODEL_UNAVAILABLE", f"MainAgent HTTP {exc.response.status_code}，请检查密钥、模型和工具调用支持。") from None
        except httpx.HTTPError:
            raise ModelServiceError("NETWORK_ERROR", "MainAgent 连接失败或超时，请检查通用模型接口。") from None
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise ModelServiceError("INVALID_RESPONSE", "MainAgent 响应不完整或工具参数无效，请检查接口的工具调用支持。") from None
