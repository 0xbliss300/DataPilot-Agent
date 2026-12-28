"""本机 DataPilot-RL 原生 v1 生成协议。"""
from dataclasses import asdict

import httpx

from .chat import ChatClient
from .contracts import GenerateSQLResponse
from .errors import ModelServiceError


class RLHttpClient(ChatClient):
    def __init__(self, model, base="http://127.0.0.1:8000/v1", transport=None):
        super().__init__("local", model, base, "", transport)
        self.provider = "rl"

    def generate(self, request, *, timeout=60):
        """校验响应关联字段，服务错误只返回安全分类。"""
        self.last_usage = (None, None)
        self._verified.set(False)
        if request.model_version != self.model:
            raise ModelServiceError("MODEL_MISMATCH", "请求模型不一致")
        try:
            with httpx.Client(timeout=timeout, transport=self.transport, trust_env=False) as client:
                r = client.post(self.base + "/sql/generate", json=asdict(request))
                r.raise_for_status()
                data = r.json()
        except httpx.TimeoutException:
            raise TimeoutError("模型调用超时") from None
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (408, 504):
                raise TimeoutError("服务超时") from None
            raise ModelServiceError("MODEL_UNAVAILABLE", "模型服务不可用") from None
        except httpx.HTTPError:
            raise ModelServiceError("NETWORK_ERROR", "无法连接模型服务") from None
        except ValueError:
            raise ModelServiceError("INVALID_RESPONSE", "无效 JSON") from None
        if (not isinstance(data, dict) or data.get("request_id") != request.request_id
                or set(data) - {"request_id", "model_version", "finish_reason", "source", "sql"}
                or data.get("source", "model") != "model"):
            raise ModelServiceError("INVALID_RESPONSE", "响应不符合生成契约")
        if data.get("model_version") != self.model:
            raise ModelServiceError("MODEL_MISMATCH", "服务模型不一致")
        if data.get("finish_reason") != "stop":
            raise ModelServiceError("TRUNCATED", "服务未正常结束生成")
        if not isinstance(data.get("sql"), str) or not data["sql"].strip():
            raise ModelServiceError("INVALID_RESPONSE", "服务未返回 SQL")
        self._verified.set(True)
        return GenerateSQLResponse(request.request_id, self.model, data["sql"].strip(), source=self.provider)
