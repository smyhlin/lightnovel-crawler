"""Optional Workspace side channel. Never mix progress JSON with CLI output."""

import json
import os
from time import monotonic
from typing import Optional

from ... import is_workspace


class CrawlEvents:
    def __init__(self) -> None:
        self.fd: Optional[int] = None
        self.last_update = 0.0
        if is_workspace and "WORKSPACE_LN_EVENTS" in os.environ:
            self.fd = int(os.environ["WORKSPACE_LN_EVENTS"])
            os.set_inheritable(self.fd, False)

    def send(self, event: str, **fields: object) -> None:
        if self.fd is not None:
            record = json.dumps({"type": event, **fields}, separators=(",", ":")).encode()
            if len(record) >= 4096:
                raise ValueError("Workspace event too large")
            os.write(self.fd, record + b"\n")

    def progress(self, phase: str, done: int = 0, total: int = 0) -> None:
        if self.fd is None:
            return
        now = monotonic()
        if 0 < done < total and now - self.last_update < 1:
            return
        self.last_update = now
        self.send("progress", phase=phase, done=done, total=total)


def is_source_blocked_error(error: BaseException) -> bool:
    from requests.exceptions import RequestException
    from scraper.exceptions import Blocked, Poisoned

    from ...exceptions import ServerError

    if isinstance(error, (Blocked, Poisoned)):
        return True
    if isinstance(error, ServerError):
        return error.status_code in (401, 403, 429)
    if isinstance(error, RequestException):
        response = getattr(error, "response", None)
        return getattr(response, "status_code", None) in (401, 403, 429)
    response = getattr(error, "response", None)
    if response is not None and type(error).__name__ == "HTTPStatusError":
        return getattr(response, "status_code", None) in (401, 403, 429)
    return False
