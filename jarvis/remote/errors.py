"""HTTP error raised by handlers (own module so `python -m` and imports agree)."""

from http import HTTPStatus


class HttpError(Exception):
    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.message = message or HTTPStatus(status).phrase
