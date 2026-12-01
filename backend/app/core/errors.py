"""统一错误结构与错误码。

契约：respond body = {code, message, detail, request_id}
HTTP 状态与业务错误码分离（详见 docs/01_TECH_ARCHITECTURE.md §3）。
"""

from __future__ import annotations

from typing import Any


class ErrorCode:
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    CONFLICT = "CONFLICT"
    RATE_LIMITED = "RATE_LIMITED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    SYNC_IN_PROGRESS = "SYNC_IN_PROGRESS"
    PROFILE_INCOMPLETE = "PROFILE_INCOMPLETE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    # 导入解析与预览（P2-T1）：错误码稳定，供前端按码出文案
    IMPORT_FILE_TOO_LARGE = "IMPORT_FILE_TOO_LARGE"
    IMPORT_EMPTY_FILE = "IMPORT_EMPTY_FILE"
    IMPORT_UNSUPPORTED_FORMAT = "IMPORT_UNSUPPORTED_FORMAT"
    IMPORT_ENCODING_UNDETECTED = "IMPORT_ENCODING_UNDETECTED"
    IMPORT_INVALID_HEADER = "IMPORT_INVALID_HEADER"
    IMPORT_INVALID_STRUCTURE = "IMPORT_INVALID_STRUCTURE"
    IMPORT_TOO_MANY_ROWS = "IMPORT_TOO_MANY_ROWS"
    IMPORT_REQUIRED_COLUMNS_MISSING = "IMPORT_REQUIRED_COLUMNS_MISSING"
    IMPORT_MAPPING_INVALID = "IMPORT_MAPPING_INVALID"
    # Agent MVP（2026-11-20）：模型配置与上游调用
    LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"
    LLM_ROUTE_MISSING = "LLM_ROUTE_MISSING"
    LLM_UPSTREAM_ERROR = "LLM_UPSTREAM_ERROR"
    LLM_BAD_RESPONSE = "LLM_BAD_RESPONSE"
    LLM_BUDGET_EXCEEDED = "LLM_BUDGET_EXCEEDED"
    LLM_BUDGET_UNAVAILABLE = "LLM_BUDGET_UNAVAILABLE"
    LLM_ATTEMPT_EXISTS = "LLM_ATTEMPT_EXISTS"


class AppError(Exception):
    """业务异常基类：路由层不得写裸 HTTPException，统一抛本类由处理器转换。"""

    status_code: int = 500
    code: str = ErrorCode.INTERNAL_ERROR

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        detail: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code
        self.detail = detail


class NotFoundError(AppError):
    status_code = 404
    code = ErrorCode.NOT_FOUND


class ValidationAppError(AppError):
    status_code = 422
    code = ErrorCode.VALIDATION_ERROR


class ConflictError(AppError):
    status_code = 409
    code = ErrorCode.CONFLICT


class NotImplementedFeatureError(AppError):
    """Phase 1 占位：接口已定义、实现在后续阶段填充。"""

    status_code = 501
    code = ErrorCode.NOT_IMPLEMENTED


class DatabaseUnavailableError(AppError):
    status_code = 503
    code = ErrorCode.DATABASE_UNAVAILABLE


class PayloadTooLargeError(AppError):
    """上传体积超限（导入文件）。"""

    status_code = 413
    code = ErrorCode.IMPORT_FILE_TOO_LARGE
