"""服务端共用的错误转换：把业务层抛出的异常统一换成 HTTP 状态码。"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

# 值为状态码时沿用异常消息；为 (状态码, 文字) 时改用固定提示。
ErrorMapping = dict[type[BaseException], int | tuple[int, str]]

NOT_FOUND: ErrorMapping = {FileNotFoundError: 404}
NOT_FOUND_OR_CONFLICT: ErrorMapping = {FileNotFoundError: 404, RuntimeError: 409}


def install_error_handlers(app: FastAPI) -> None:
    """参数错误（ValueError）统一返回 400；主应用与各工作空间子应用共用。"""

    @app.exception_handler(ValueError)
    async def bad_input(request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)


@contextmanager
def http_errors(mapping: ErrorMapping) -> Iterator[None]:
    """按映射把块内抛出的异常转换为 HTTPException，未列出的异常原样抛出。"""
    try:
        yield
    except tuple(mapping) as exc:
        target = next(value for kind, value in mapping.items() if isinstance(exc, kind))
        status, detail = target if isinstance(target, tuple) else (target, str(exc))
        raise HTTPException(status_code=status, detail=detail) from exc
