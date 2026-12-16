# -*- coding: utf-8 -*-
from typing import Any, Iterable, List
from urllib.parse import urljoin, urlsplit

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate

API_URL = "https://api.novelbuddy.me"
READER_URL = "https://novelbuddy.me/"
ALIAS_FIELDS = (
    "alternative_names",
    "alternative_name",
    "other_names",
    "aliases",
    "alt_names",
    "alt_name",
)


def _reader_url(path: str, origin: str = READER_URL) -> str:
    url = urljoin(origin or READER_URL, path.strip()) if path else ""
    return "https://" + url[7:] if url.startswith("http://") else url


def _labels(values: Any) -> List[str]:
    labels = []
    for value in values if isinstance(values, list) else (values,):
        name = value.get("name") if isinstance(value, dict) else value
        if isinstance(name, str) and name.strip():
            labels.append(name.strip())
    return labels


class NovelbuddyCrawler(SoupTemplate):
    base_url = [
        READER_URL,
        "https://novelbuddy.io/",
        "https://novelbuddy.com/",
    ]

    has_mtl = True
    can_search = True
    strip_reader_ads = True

    chapter_body_selector = "article .novel-tts-content"

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self.scraper.get_json(f"{API_URL}/titles/search", params={"q": query})
        origin = self.scraper.origin
        for item in (data.get("data") or {}).get("items") or []:
            title, url = item.get("name"), item.get("url")
            if not title or not url:
                continue
            metadata = {
                key: item[key]
                for key in (
                    "authors",
                    "author",
                    "chapters_count",
                    "status",
                    "summary",
                    *ALIAS_FIELDS,
                )
                if item.get(key) is not None
            }
            for key in ("cover", "cover_url"):
                if item.get(key):
                    metadata[key] = _reader_url(item[key], origin)
            if item.get("genres"):
                metadata["genres"] = _labels(item["genres"])
            stats = item.get("stats")
            if isinstance(stats, dict) and stats.get("chapters_count") is not None:
                metadata["chapters_count"] = stats["chapters_count"]
            # Latest chapter numbers are labels, not counts.
            latest = item.get("latest_chapters")
            if isinstance(latest, list) and latest and isinstance(latest[0], dict):
                metadata["latest_chapters"] = [{"number": latest[0].get("number")}]
            yield SearchResult(
                title=title,
                url=_reader_url(url, origin),
                info=item.get("status") or "",
                metadata=metadata,
            )

    def _title_id(self, url: str) -> str:
        parts = urlsplit(url).path.strip("/").split("/")
        if len(parts) > 1 and parts[0] == "titles":
            return parts[1].split("-", 1)[0]
        slug = parts[0]
        lookup = self.scraper.get_json(f"{API_URL}/titles/by-slug/{slug}")
        return lookup["data"]["title_sqid"]

    def read_novel(self, novel: Novel) -> None:
        title_url = f"{API_URL}/titles/{self._title_id(novel.url)}"
        title = self.scraper.get_json(title_url)["data"]["title"]
        novel.language = novel.language or self.language
        novel.title = title["name"]
        novel.cover_url = _reader_url(title.get("cover") or "")
        novel.author = ", ".join(_labels(title.get("authors")))
        novel.tags = _labels(title.get("genres"))
        novel.status = title.get("status") or ""
        novel.alternative_names = list(
            dict.fromkeys(name for key in ALIAS_FIELDS for name in _labels(title.get(key)))
        )
        novel.synopsis = self.cleaner.extract_contents(PageSoup.create(title.get("summary") or ""))

        # Detail only includes the newest fifty; the TOC endpoint returns all, newest first.
        chapters = self.scraper.get_json(f"{title_url}/chapters")["data"]["chapters"]
        novel.volumes = []
        novel.chapters = []
        for item in reversed(chapters):
            if url := item.get("url"):
                number = item.get("number")
                label = item.get("name") or (f"Chapter {number}" if number is not None else "")
                novel.add_chapter(title=label, url=_reader_url(url))

    def build_chapter_url(self, chapter: Chapter) -> str:
        return _reader_url(chapter.url)
