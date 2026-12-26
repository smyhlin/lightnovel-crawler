"""Optional Workspace side channel. Never mix progress JSON with CLI output."""

import json
import os
import signal
from time import monotonic
from typing import Mapping, Optional

try:
    import resource
except ImportError:  # pragma: no cover - non-POSIX platforms
    resource = None  # type: ignore[assignment]

from ... import is_workspace

DEFAULT_MAX_OUTPUT_BYTES = 256 << 20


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

    current: Optional[BaseException] = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (Blocked, Poisoned)):
            return True
        if isinstance(current, ServerError) and current.status_code in (401, 403, 429):
            return True
        if isinstance(current, RequestException) or type(current).__name__ == "HTTPStatusError":
            response = getattr(current, "response", None)
            if getattr(response, "status_code", None) in (401, 403, 429):
                return True
        current = current.__cause__
    return False


def resolve_output_size_limit(env: Optional[Mapping[str, str]] = None) -> int:
    """Resolve the effective headless EPUB size ceiling in bytes.

    Honors WORKSPACE_LN_MAX_OUTPUT_BYTES (capped at DEFAULT_MAX_OUTPUT_BYTES)
    and never exceeds an inherited soft or hard RLIMIT_FSIZE. Independent of
    whether the WORKSPACE_LN_EVENTS side channel is enabled.
    """
    source = os.environ if env is None else env
    raw = source.get("WORKSPACE_LN_MAX_OUTPUT_BYTES")
    if raw is None or not raw.strip():
        budget = DEFAULT_MAX_OUTPUT_BYTES
    else:
        budget = int(raw.strip())
        if budget <= 0:
            raise ValueError("WORKSPACE_LN_MAX_OUTPUT_BYTES must be positive")
        budget = min(budget, DEFAULT_MAX_OUTPUT_BYTES)

    if resource is not None and hasattr(resource, "RLIMIT_FSIZE"):
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        if hard != resource.RLIM_INFINITY:
            budget = min(budget, hard)
        if soft != resource.RLIM_INFINITY:
            budget = min(budget, soft)
    return budget


def apply_output_size_limit(limit_bytes: Optional[int] = None) -> int:
    """Apply the bounded RLIMIT_FSIZE ceiling without ever raising hard limits."""
    effective = resolve_output_size_limit() if limit_bytes is None else limit_bytes
    if effective <= 0:
        raise ValueError("Output size limit must be positive")
    if hasattr(signal, "SIGXFSZ"):
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    if resource is not None and hasattr(resource, "RLIMIT_FSIZE"):
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        new_hard = effective if hard == resource.RLIM_INFINITY else min(hard, effective)
        new_soft = min(effective, new_hard)
        if soft != resource.RLIM_INFINITY:
            new_soft = min(new_soft, soft)
        resource.setrlimit(resource.RLIMIT_FSIZE, (new_soft, new_hard))
        return new_soft
    return effective
