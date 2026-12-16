# -*- coding: utf-8 -*-
import re
from typing import Iterable
from urllib.parse import urlencode, urljoin, urlsplit

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException


def _https_url(base: str, url: str) -> str:
    url = urljoin(base, url)
    return "https://" + url[7:] if url.startswith("http://") else url


class LightNovelPubOrg(SoupTemplate):
    base_url = [
        "https://lightnovelpub.org/",
        "https://www.lightnovelpub.org/",
    ]

    can_search = True
    strip_reader_ads = True

    novel_title_selector = "div.novel-info h1"
    novel_cover_selector = "div.novel-cover-container img"
    novel_author_selector = "p.novel-author a.author-link"
    novel_tags_selector = "div.genre-tags span"
    novel_synopsis_selector = "div.summary-content"

    chapter_body_selector = "div.chapter-content"

    def search(self, query: str) -> Iterable[SearchResult]:
        origin = self.scraper.origin
        params = urlencode({"q": query.lower(), "search_type": "title"})
        search_url = urljoin(origin, f"api/search/?{params}")
        for item in self.scraper.get_json(search_url)["novels"]:
            metadata = {}
            latest = item.get("latest_chapter_number")
            if latest is not None:
                metadata["latest_chapter"] = f"Chapter {latest}"
            count = item.get("chapters_count")
            if isinstance(count, int) and not isinstance(count, bool):
                metadata["chapters_count"] = count
            for key in ("alternative_names", "author", "status"):
                if value := item.get(key):
                    metadata[key] = value
            if cover := item.get("cover_url"):
                metadata["cover_url"] = _https_url(origin, cover)
            yield SearchResult(
                title=item["title"].strip(),
                url=_https_url(origin, f"novel/{item['slug']}/"),
                info=metadata.get("latest_chapter", ""),
                metadata=metadata,
            )

    def build_novel_url(self, novel: Novel) -> str:
        parts = urlsplit(_https_url(self.scraper.origin, novel.url))
        return parts._replace(path=parts.path.rstrip("/") + "/", query="", fragment="").geturl()

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_cover(soup, novel)
        if novel.cover_url:
            novel.cover_url = _https_url(self.build_novel_url(novel), novel.cover_url)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        # The source links only the first chapter. Its stats grid reports the TOC's size.
        stat = soup.select_one(".novel-stats-grid .stat-value")
        count = stat.get_text(" ", strip=True) if stat else ""
        match = re.fullmatch(r"(\d+|\d{1,3}(?:,\d{3})+)(?:\s+chapters?)?", count, re.I)
        if not match:
            raise LNException("No chapter count in novel stats grid")
        total = int(match[1].replace(",", ""))
        base = self.build_novel_url(novel)
        for number in range(1, total + 1):
            novel.add_chapter(title=f"Chapter {number}", url=f"{base}chapter/{number}/")
        novel.chapter_count = total

        status = soup.select_one(".novel-info .novel-status, [itemprop='creativeWorkStatus']")
        if status:
            novel.status = status.get("content") or status.get_text(" ", strip=True)
        aliases = [
            tag.get("content") or tag.get_text(" ", strip=True)
            for tag in soup.select(".novel-info [itemprop='alternateName']")
        ]
        novel.alternative_names = list(dict.fromkeys(name for name in aliases if name))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        # The list carries no titles, so the real one is only knowable here.
        title = soup.select_one(".chapter-title")
        if title:
            chapter.title = title.get_text(" ", strip=True)
        self.parse_chapter_body(soup.select_one(self.chapter_body_selector), chapter)
