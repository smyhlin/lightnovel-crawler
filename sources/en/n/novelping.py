"""NovelPing's public search pages and JSON book and chapter API."""

import re
from typing import Iterable
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit

from lncrawl.core import Chapter, Crawler, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException

_ORIGIN = "https://novelping.com/"
_CHAPTER_NUMBER = re.compile(r"Chapter\s+([0-9]+(?:\.[0-9]+)?)(?=\s|:|$)", re.I)
_STATUS = {0: "Ongoing", 1: "Completed"}


class NovelPingCrawler(Crawler):
    base_url = [_ORIGIN]
    can_search = True
    strip_reader_ads = True

    _api_headers = {
        "accept": "application/json",
        "x-client-platform": "web-desktop",
        "x-device-type": "desktop",
        "x-site-host": "novelping.com",
        "x-version-app": "web-desktop",
    }

    request_rate_limit = 4

    @staticmethod
    def _slugs(url: str) -> list[str]:
        route, _, path = urlsplit(url).path.lstrip("/").partition("/")
        parts = path.rstrip("/").split("/")
        if route not in {"book", "novel", "chapter"} or not parts[0]:
            raise LNException("NovelPing novel slug is missing")
        return [unquote(part) for part in parts]

    @staticmethod
    def _book_url(slug: str) -> str:
        return f"{_ORIGIN}book/{quote(slug, safe='')}"

    @staticmethod
    def _cover_url(url: str) -> str:
        if not url:
            return ""
        target = urlsplit(urljoin(_ORIGIN, url.strip()))
        return (
            target._replace(scheme="https").geturl() if target.scheme in {"http", "https"} else ""
        )

    @staticmethod
    def _chapter_number(title: str) -> str:
        match = _CHAPTER_NUMBER.match(title)
        return match[1] if match else ""

    def _get_json(self, path: str):
        return self.scraper.get_json(f"{_ORIGIN}api-web/{path}", headers=self._api_headers)

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{_ORIGIN}search?{urlencode({'keyword': query})}")
        for row in soup.select("#search-results > .row"):
            link = row.select_one("h3.novel-title > a[href]")
            if not link:
                continue
            title = (link.get("title") or link.get_text(" ", strip=True)).strip()
            if not title:
                continue
            author = row.select_one(".author")
            cover = row.select_one("img.cover")
            latest = row.select_one(".text-info .chapter-title")
            latest_title = latest.get_text(" ", strip=True) if latest else ""
            metadata = {}
            if author and (name := author.get_text(" ", strip=True)):
                metadata["author"] = name
            if cover and (url := self._cover_url(cover.get("data-src") or cover.get("src", ""))):
                metadata["cover_url"] = url
            if row.select_one(".label-full"):
                metadata["status"] = "Completed"
            # Search cards advertise the latest installment, not the number of chapters.
            if number := self._chapter_number(latest_title):
                metadata["latest_chapters"] = [{"number": number}]
            yield SearchResult(
                title=title,
                url=self._book_url(self._slugs(link["href"])[0]),
                info=latest_title,
                metadata=metadata,
            )

    def read_novel(self, novel: Novel) -> None:
        slug = self._slugs(novel.url)[0]
        info = self._get_json(f"novels/{quote(slug, safe='')}")["item"]["novelInfo"]
        # novel_id is canonical even when this API was queried with an old slug.
        slug = info["novel_id"]
        novel.url = self._book_url(slug)
        soup = self.scraper.get_soup(novel.url)

        novel.title = info["novel_name"].strip()
        novel.author = (info.get("novel_author") or "").strip()
        novel.tags = info.get("novel_genres") or []
        novel.synopsis = info.get("novel_desc") or ""
        novel.language = novel.language or self.language
        if cover := soup.select_one('meta[property="og:image"], meta[itemprop="image"]'):
            novel.cover_url = self._cover_url(cover.get("content", ""))
        if status := _STATUS.get(info.get("novel_status")):
            novel.status = status
        # The API's novel_ids are historical URL slugs, not alternative titles.
        aliases = [
            name
            for tag in soup.select('[itemprop="alternateName"]')
            if (name := (tag.get("content") or tag.get_text(" ", strip=True)).strip())
        ]
        if aliases:
            novel.aliases = list(dict.fromkeys(aliases))
        recent = info.get("recentChapter") or {}
        if latest := self._chapter_number((recent.get("chapter_name") or "").strip()):
            novel.latest_chapter = latest

        novel.volumes = []
        novel.chapters = []
        # Omitting page and limit returns the full list, in site order.
        data = self._get_json(f"novels/{quote(slug, safe='')}/chapters?sort=asc")
        seen = set()
        for item in data["items"]:
            chapter_slug = item["chapter_id"]
            if chapter_slug not in seen:
                seen.add(chapter_slug)
                novel.add_chapter(
                    title=item["chapter_name"].strip(),
                    url=f"{novel.url}/{quote(chapter_slug, safe='')}",
                )
        novel.chapter_count = len(novel.chapters)

    def download_chapter(self, chapter: Chapter) -> None:
        parts = self._slugs(chapter.url)
        if len(parts) != 2 or not parts[1]:
            raise LNException("NovelPing chapter slug is missing")
        slug, chapter_slug = (quote(part, safe="") for part in parts)
        item = self._get_json(f"novels/{slug}/chapters/{chapter_slug}")["item"]
        if item.get("show_button_unlock"):
            raise LNException("NovelPing chapter is locked")
        info = item["chapterInfo"]
        html = info.get("chapter_content")
        if not html:
            raise LNException("NovelPing chapter content is missing")
        if title := info.get("chapter_name"):
            chapter.title = title.strip()
        soup = PageSoup.create(html)
        self.cleaner.clean_contents(soup)
        body = soup.select_one("body") or soup
        chapter.body = body.inner_html
