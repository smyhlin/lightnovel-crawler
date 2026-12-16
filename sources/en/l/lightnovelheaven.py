# -*- coding: utf-8 -*-
import re
from typing import Iterable, Optional
from urllib.parse import urlencode, urljoin, urlsplit

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, Volume
from lncrawl.templates.wordpress import WordpressTemplate


def _text(tag: PageSoup) -> str:
    return tag.get_text(" ", strip=True) if tag else ""


def _aliases(value: str, title: str) -> list[str]:
    names = {}
    for name in re.split(r"[,，;]", value):
        name = name.strip()
        if name and name.casefold() != title.casefold():
            names.setdefault(name.casefold(), name)
    return list(names.values())


class LightNovelHeaven(WordpressTemplate):
    base_url = "https://lightnovelheaven.com/"
    can_search = True
    strip_reader_ads = True
    novel_author_selector = ".author-content a"
    chapter_list_selector = "li.wp-manga-chapter a[href]"
    chapter_body_selector = ".reading-content > .text-left"

    def initialize(self) -> None:
        super().initialize()
        # Strip only the promotional synopsis heading, not headings in the novel text.
        self.cleaner.bad_tags.discard("h3")

    def build_search_url(self, query: str) -> str:
        params = urlencode({"s": query, "post_type": "wp-manga"})
        return urljoin(self.scraper.origin, f"?{params}")

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        origin = self.scraper.origin
        link = soup.select_one(self.search_item_url_selector)
        title = _text(link)
        latest = _text(soup.select_one(".latest-chap .chapter a"))
        cover = soup.select_one(".tab-thumb img")
        src = (cover.get("data-src") or cover.get("src")) if cover else ""
        metadata = {
            "latest_chapter": latest,
            "alternative_names": _aliases(
                _text(soup.select_one(".mg_alternative .summary-content")), title
            ),
            "cover_url": self._https_url(origin, src) if src else "",
            "author": ", ".join(_text(author) for author in soup.select(".mg_author a")),
            "status": _text(soup.select_one(".mg_status .summary-content")),
        }
        # The newest chapter number is a label, not necessarily the TOC's length.
        return SearchResult(
            title=title,
            url=self._https_url(origin, link["href"]),
            info=latest,
            metadata=metadata,
        )

    @staticmethod
    def _https_url(base: str, url: str) -> str:
        url = urljoin(base, url)
        return "https://" + url[7:] if url.startswith("http://") else url

    def read_novel(self, novel: Novel) -> None:
        url = urlsplit(self._https_url(self.scraper.origin, novel.url))
        novel.url = url._replace(path=url.path.rstrip("/") + "/", query="", fragment="").geturl()
        super().read_novel(novel)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_cover(soup, novel)
        if novel.cover_url:
            novel.cover_url = self._https_url(novel.url, novel.cover_url)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        for heading in soup.select(
            '.description-summary h3:has(a[href^="https://lightnovelheaven.com"])'
        ):
            heading.extract()
        super().parse_summary(soup, novel)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        for row in soup.select(".post-content_item"):
            label = _text(row.select_one(".summary-heading"))
            value = _text(row.select_one(".summary-content"))
            if label == "Alternative":
                novel.alternative_names = _aliases(value, novel.title)
            elif label == "Status":
                novel.status = value

        super().parse_toc(soup, novel)
        novel.chapter_count = len(novel.chapters)
        if novel.chapters:
            novel.latest_chapter = novel.chapters[-1].title

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        inline = tag.select(self.chapter_list_selector)
        if inline:
            return reversed(inline)
        return super().select_chapter_tags(tag, novel, volume)

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.title = _text(soup)

    def parse_chapter_url(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.url = self._https_url(self.scraper.origin, soup["href"])
