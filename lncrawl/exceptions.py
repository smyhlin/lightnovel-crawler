from typing import TYPE_CHECKING, Any

from PIL import UnidentifiedImageError
from requests.exceptions import RequestException

# `AbortedException` is lncrawl's own exported name and stays as it is: the scraper
# renamed the class to `Aborted` in 1.0, and chasing that through ~45 raise/except
# sites would churn every job handler for no behavioural change.
from scraper.browser import RenderError, SolveError
from scraper.exceptions import Aborted as AbortedException, Blocked, Poisoned

if TYPE_CHECKING:
    # Service errors are resolved lazily via __getattr__.
    from ._server_errors import (
        ServerError,
        ServerErrors,
        WebSocketError,
        WebSocketErros,
        get_exception_handlers,
    )

__all__ = [
    "LNException",
    "OutputSizeLimitError",
    "ServerError",
    "ServerErrors",
    "WebSocketError",
    "WebSocketErros",
    "AbortedException",
    "ScraperErrorGroup",
    "get_exception_handlers",
]


class LNException(Exception):
    pass


class OutputSizeLimitError(LNException):
    """Raised when a generated output archive exceeds the allowed byte budget."""

    def __init__(self, limit_bytes: int | None = None, actual_bytes: int | None = None) -> None:
        self.limit_bytes = limit_bytes
        self.actual_bytes = actual_bytes
        message = "EPUB output exceeds maximum allowed file size"
        if limit_bytes is not None:
            message += f" ({limit_bytes} bytes)"
        super().__init__(message)


ScraperErrorGroup = (
    Blocked,
    Poisoned,
    RenderError,
    SolveError,
    RequestException,
    UnidentifiedImageError,
)

# Names served lazily from the shared error catalog.
_SERVER_NAMES = frozenset(
    {
        "ServerError",
        "ServerErrors",
        "WebSocketError",
        "WebSocketErros",
        "get_exception_handlers",
    }
)


def __getattr__(name: str) -> Any:
    if name in _SERVER_NAMES:
        from . import _server_errors

        return getattr(_server_errors, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
