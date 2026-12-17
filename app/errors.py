from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ):
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details
        super().__init__(message)


class ValidationFailed(AppError):
    def __init__(self, message: str):
        super().__init__("VALIDATION_ERROR", message, status_code=400)


class AuthenticationFailed(AppError):
    def __init__(self, message: str = "Invalid or missing authentication token."):
        super().__init__("UNAUTHORIZED", message, status_code=401)


class NotFoundError(AppError):
    def __init__(self, message: str = "Record not found."):
        super().__init__("NOT_FOUND", message, status_code=404)


class InsufficientStockError(AppError):
    def __init__(self, message: str, details: dict[str, Any]):
        super().__init__(
            "INSUFFICIENT_STOCK",
            message,
            status_code=409,
            details=details,
        )


class NeedsClarification(Exception):
    def __init__(self, message: str, missing_fields: list[str] | None = None):
        self.message = message
        self.missing_fields = missing_fields or []
        super().__init__(message)


def error_body(
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code,
        "message": message,
    }
    if details is not None:
        error["details"] = details
    return {
        "success": False,
        "error": error,
    }


async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(exc.code, exc.message, details=exc.details),
    )


async def clarification_handler(_request: Request, exc: NeedsClarification) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "success": False,
            "status": "needs_clarification",
            "message": exc.message,
            "missing_fields": exc.missing_fields,
            "error": {
                "code": "NEEDS_CLARIFICATION",
                "message": exc.message,
            },
        },
    )


async def request_validation_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    missing = []
    messages = []
    for err in exc.errors():
        loc = [str(part) for part in err.get("loc", []) if part != "body"]
        field = loc[-1] if loc else "request"
        if err.get("type") == "missing":
            missing.append(field)
        messages.append(err.get("msg", "Invalid request"))

    if missing and all(
        err.get("type") == "missing" for err in exc.errors() if err.get("type")
    ):
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "status": "needs_clarification",
                "message": "Required information is missing.",
                "missing_fields": missing,
                "error": {
                    "code": "NEEDS_CLARIFICATION",
                    "message": "Required information is missing.",
                },
            },
        )

    return JSONResponse(
        status_code=400,
        content=error_body(
            "VALIDATION_ERROR",
            messages[0] if messages else "Invalid request.",
        ),
    )
