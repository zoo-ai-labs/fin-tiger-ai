class AgentError(Exception):
    def __init__(self, code, message, http_status=400, retryable=False, retry_after=None):
        super().__init__(code)  # exception text must never contain SQL, credentials or raw model text
        self.code, self.safe_message = code, message
        self.http_status, self.retryable, self.retry_after = http_status, retryable, retry_after


class Forbidden(AgentError):
    def __init__(self, reason="FORBIDDEN"):
        super().__init__("FORBIDDEN", "请求超出当前查询权限或包含不支持的执行操作。", 403)
        self.reason = reason


class ModelFailure(AgentError):
    def __init__(self, code="MODEL_TIMEOUT", repairable=False):
        self.repairable = repairable
        super().__init__(
            code, "模型服务暂时不可用。", 504 if code in {"MODEL_TIMEOUT", "REQUEST_TIMEOUT"} else 502, True
        )


class PlanRejected(ValueError):
    pass
