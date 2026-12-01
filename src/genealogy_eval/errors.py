from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class OrganizerError(HTTPException):
    def __init__(self, status: int, code: str, message: str, *, retry_after: int | None = None):
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
        if retry_after is not None:
            headers["Retry-After"] = str(retry_after)
        super().__init__(status, detail=message, headers=headers)
        self.code = code

    def response(self) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": self.code, "message": self.detail}},
            status_code=self.status_code,
            headers=self.headers,
        )


def invalid_key() -> OrganizerError:
    return OrganizerError(401, "invalid_api_key", "Invalid or missing API key.")
