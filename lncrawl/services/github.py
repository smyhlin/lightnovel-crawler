import gzip
import hashlib
import io
import logging
from pathlib import Path
import time
from urllib.parse import quote, urljoin

from ..context import ctx
from ..dao import User
from ..exceptions import ServerErrors
from ..server.models import CrawlerIndex, PRCreateRequest, PRResponse
from ..utils.event_lock import EventLock
from ..utils.github import GithubClient

logger = logging.getLogger(__name__)


class GitHubService:
    def __init__(self) -> None:
        self._lock = EventLock()
        self._index: CrawlerIndex
        self._last_index_fetch = float("-inf")

    def close(self):
        self._lock.abort()

    def fetch_online_source(self, ignore_cache=False) -> CrawlerIndex:
        with self._lock:
            if ignore_cache or time.monotonic() - self._last_index_fetch > 60:
                index_url = ctx.config.crawler.index_file_download_url
                compressed = ctx.http.get(index_url)
                with gzip.GzipFile(fileobj=io.BytesIO(compressed), mode="rb") as fp:
                    json_str = fp.read().decode()
                    self._index = CrawlerIndex.model_validate_json(json_str)
                    self._last_index_fetch = time.monotonic()
            return self._index

    def download_online_source(self, file_path: str) -> None:
        with self._lock:
            parts = file_path.split("/")
            if (
                parts[0] != "sources"
                or not file_path.endswith(".py")
                or any(part in ("", ".", "..") or "\\" in part or ":" in part for part in parts)
            ):
                raise ValueError("Expected an adapter path under sources/")
            root = ctx.config.crawler.user_sources.resolve()
            dst_file = root.joinpath(*parts[1:]).resolve()
            if not dst_file.is_relative_to(root):
                raise ValueError("Adapter destination escapes the user source directory")
            index_url = ctx.config.crawler.index_file_download_url
            raw_url = urljoin(index_url, f"../{quote(file_path)}")
            ctx.http.download(raw_url, dst_file)

    def get_source_code(self, domain: str) -> str:
        crawler = ctx.sources.get_crawler(domain)
        crawler_file = getattr(crawler, "__file__", None)
        if not crawler_file:
            raise ServerErrors.no_such_file.with_extra("crawler.__file__")
        file = Path(crawler_file)
        if not file.exists():
            raise ServerErrors.no_such_file.with_extra(crawler_file)
        return file.read_text(encoding="utf-8")

    def fetch_source_pr(self, domain: str) -> PRResponse:
        branch = f"fix/{domain}"
        with GithubClient() as gh:
            pr = gh.find_open_pr(branch)
            if not pr:
                raise ServerErrors.not_found.with_extra("No PR found for the domain")

            return PRResponse(
                url=pr["html_url"],
                number=pr["number"],
                branch=pr["head"]["ref"],
            )

    def create_source_pr(
        self,
        user: User,
        domain: str,
        req: PRCreateRequest,
    ) -> PRResponse:
        source = ctx.sources.get_source(domain)

        branch = f"fix/{domain}"
        title = req.title.strip().capitalize()
        body = req.body

        user_hash = hashlib.shake_256(user.email.encode()).hexdigest(6)
        labels = ["source-update", f"user:{user_hash}"]

        with GithubClient() as gh:
            pr = gh.find_open_pr(branch)
            if not pr:
                gh.ensure_branch(branch)

            committed = gh.commit_file(
                message=title,
                branch=branch,
                content=req.content,
                file_path=source.file_path,
                user_name=user.name or "Server User",
                user_email=user.email,
            )

            if pr:
                gh.update_pr(pr["number"], title, body)
            elif not committed:
                raise ServerErrors.invalid_input.with_extra(
                    "Source content is identical to the current version"
                )
            else:
                pr = gh.create_pr(title, body, branch)

            gh.add_labels(pr["number"], labels)

            return PRResponse(
                url=pr["html_url"],
                number=pr["number"],
                branch=pr["head"]["ref"],
            )
