"""保留旧的 ValueError 和 TimeoutError 捕获语义。"""


class ResourceError(ValueError):
    pass


class ResourceNotFound(ResourceError):
    pass


class ResourceAlreadyRegistered(ResourceError):
    pass


class ResourceDenied(ResourceError):
    pass


class ResourceValidationError(ResourceError):
    pass


class ResourceTimeout(TimeoutError, ResourceError):
    pass


class ResourceLimitExceeded(ResourceError):
    pass


class ResourceExecutionError(ResourceError):
    pass


class QueryTimeout(ResourceTimeout):
    pass


class QueryError(ResourceExecutionError):
    """允许修订的 SQL 错误。"""


class QueryDenied(ResourceDenied):
    """禁止修订重试的授权错误。"""
