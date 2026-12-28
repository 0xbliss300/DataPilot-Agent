"""回环 Chat Completions 接口，要求服务明确返回模型别名。"""
from .chat import ChatClient
from .errors import ModelServiceError


class VLLMClient(ChatClient):
    def __init__(self, model, base="http://127.0.0.1:8000/v1", transport=None):
        super().__init__("local", model, base, "", transport)
        self.provider = "vllm"

    def _check_identity(self, payload, expected):
        super()._check_identity(payload, expected)
        if not self.model_verified:
            raise ModelServiceError("MODEL_MISMATCH", "服务未确认模型版本")

    def generate(self, request, *, timeout=60):
        if request.model_version != self.model:
            raise ModelServiceError("MODEL_MISMATCH", "请求模型与部署别名不一致")
        return super().generate(request, timeout=timeout)
