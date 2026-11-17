"""One error type for the write APIs, so every failure has the same JSON shape.

    {"success": false, "error": "<short_code>", "message": "<plain explanation>"}

Messages are written for the voice agent to relay. They never contain database
details, secrets or the customer's own data.
"""

from fastapi import Request
from fastapi.responses import JSONResponse


class ApiError(Exception):
    def __init__(
        self, status_code: int, code: str, message: str, **extra: object
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra


async def api_error_handler(_request: Request, error: ApiError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={
            "success": False,
            "error": error.code,
            "message": error.message,
            **error.extra,
        },
    )
