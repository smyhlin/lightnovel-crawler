# -*- coding: utf-8 -*-
import re
from typing import Iterable, Optional
from urllib.parse import urljoin, urlsplit

from lncrawl.core import Novel, PageSoup, SoupTemplate, Volume

CANONICAL = "https://novellive.app"
MIRROR_HOST = re.compile(
    r"^https?://(?:www\.)?(?:novellive\.(?:app|org)|noveltrust\.com|lightnovelpub\.me)(?=/|$)"
)
PAGE_PATH = re.compile(r"/book/[^/]+/(\d+)/?$")


class NovelLiveCrawler(SoupTemplate):
    base_url = [
        "https://novellive.app/",
        "https://novellive.org/",
        "https://noveltrust.com/",
        "https://lightnovelpub.me/",
    ]

    strip_reader_ads = True
    novel_title_selector = ".m-desc h1.tit"
    novel_cover_selector = ".m-imgtxt img"
    novel_author_selector = "a[href*='/author/']"
    novel_tags_selector = ".m-imgtxt a[href*='/genres/']"
    novel_synopsis_selector = ".m-desc .txt"
    chapter_body_selector = ".m-read .txt"

    def canonical_url(self, url: str) -> str:
        return MIRROR_HOST.sub(CANONICAL, url, count=1)

    def build_novel_url(self, novel: Novel) -> str:
        parts = urlsplit(self.canonical_url(urljoin(self.scraper.origin, novel.url)))
        path = parts.path.rstrip("/")
        if PAGE_PATH.fullmatch(path):
            path = path.rsplit("/", 1)[0]
        return parts._replace(path=path, query="", fragment="").geturl()

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_cover(soup, novel)
        if novel.cover_url.startswith("http://"):
            novel.cover_url = "https://" + novel.cover_url[7:]

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        base = self.build_novel_url(novel)
        seen = set()
        for row in self.select_chapter_tags(soup, novel):
            href = self.canonical_url(urljoin(f"{base}/", row["href"]))
            url = urlsplit(href)._replace(fragment="").geturl().rstrip("/")
            if url not in seen:
                seen.add(url)
                novel.add_chapter(title=row.get_text(" ", strip=True), url=url)
        novel.chapter_count = len(novel.chapters)
        if novel.chapters:
            novel.latest_chapter = novel.chapters[-1].title

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        base = self.build_novel_url(novel)
        last = 1
        for anchor in tag.select("a[href]"):
            href = self.canonical_url(urljoin(f"{base}/", anchor["href"]))
            parts = urlsplit(href)
            page = parts._replace(query="", fragment="").geturl().rstrip("/")
            if page.rsplit("/", 1)[0] == base and (found := PAGE_PATH.fullmatch(parts.path)):
                last = max(last, int(found[1]))

        yield from tag.select(".m-newest2 .ul-list5 li a[href]")
        for number in range(2, last + 1):
            page = self.scraper.get_soup(f"{base}/{number}")
            yield from page.select(".m-newest2 .ul-list5 li a[href]")
