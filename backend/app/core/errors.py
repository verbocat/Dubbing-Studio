from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class ApiError(Exception):
    def __init__(self, status: int, detail: str, code: str):
        self.status, self.detail, self.code = status, detail, code
        super().__init__(detail)


def bad_request(detail: str, code: str = "bad_request") -> ApiError:
    return ApiError(400, detail, code)


def not_found(what: str = "item") -> ApiError:
    return ApiError(404, f"That {what} was not found.", "not_found")


def forbidden(detail: str = "You do not have permission to do that.") -> ApiError:
    return ApiError(403, detail, "forbidden")


def conflict(detail: str, code: str = "conflict") -> ApiError:
    return ApiError(409, detail, code)


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(_: Request, exc: ApiError):
        return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=exc.status)

    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def _val(_: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first.get("loc", [])[1:])
        return JSONResponse(
            {"detail": f"Please check the field '{loc}': {first.get('msg', 'invalid value')}.", "code": "validation_error"},
            status_code=422,
        )
