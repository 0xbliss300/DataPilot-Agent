"""模型服务错误仅传递预定义分类与面向用户的安全提示。"""


class ModelServiceError(RuntimeError):
    """保留 RuntimeError 接口，追踪只读取 code，不解析消息内容。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
