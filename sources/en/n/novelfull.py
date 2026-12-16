# -*- coding: utf-8 -*-
import re
from typing import Iterable, Optional
from urllib.parse import urlencode, urljoin, urlsplit

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.novelfull import NovelFullTemplate


def _https(url: str) -> str:
    return "https:" + url[5:] if url.startswith("http:") else url


class NovelFullCrawler(NovelFullTemplate):
    base_url = [
        "https://novelfull.com/",
        "http://novelfull.com/",
        "https://novelfull.net/",
    ]
    can_search = True
    strip_reader_ads = True

    search_item_list_selector = (
        "#list-page .row h3.truyen-title > a[href], #list-page .row h3.title > a[href], "
        "#list-page .li .txt h3.tit > a[href]"
    )
    novel_title_selector = "h3.title, .m-info h1.tit"
    novel_cover_selector = ".book img, .m-info .m-imgtxt .pic img"
    novel_author_selector = (
        f"{NovelFullTemplate.novel_author_selector}, .m-info a[href*='/author/']"
    )
    novel_tags_selector = ".info a[href*='/genre/'], .m-info a[href*='/genre/']"
    novel_synopsis_selector = ".desc-text, #novel-summary-inner"
    _html_chapter_selector = "ul.list-chapter > li > a[href]"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            (
                ".fwn-slot-host[data-ad-slot]",
                'img[src*="proxy?container=focus"]',
            )
        )

    def build_search_url(self, query: str) -> str:
        return _https(super().build_search_url(query))

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        row = soup.find_parent(class_=["row", "li"])
        metadata = {}
        cover = self._image_url(row.select_one("img.cover, .pic img"))
        if cover:
            metadata["cover_url"] = cover
        author = row.select_one(".author")
        if author:
            metadata["author"] = author.get_text(" ", strip=True)
        genres = row.select("a[href*='/genre/']")
        if genres:
            metadata["genres"] = [tag.get_text(" ", strip=True) for tag in genres]

        status = row.select_one("a.chapter .s2")
        if row.select_one(".label-full") or (status and status.get_text(strip=True) == "Full"):
            metadata["status"] = "Completed"
        elif status:
            metadata["status"] = status.get_text(" ", strip=True)

        latest = row.select_one(".text-info a[href]")
        count = row.select_one("a.chapter .s1")
        info = ""
        if latest:
            # This title is a label, not a chapter count (numbering can skip or restart).
            info = latest.get("title") or latest.get_text(" ", strip=True)
            metadata["latest_chapter"] = info
        elif count:
            info = count.get_text(" ", strip=True)
            match = re.fullmatch(r"([\d,]+) Chapters?", info, re.IGNORECASE)
            if match:
                metadata["chapters_count"] = int(match[1].replace(",", ""))

        return SearchResult(
            title=self.parse_search_item_title(soup).strip(),
            url=_https(self.parse_search_item_url(soup)),
            info=info,
            metadata=metadata,
        )

    def build_novel_url(self, novel: Novel) -> str:
        # A pasted link to a later TOC page still represents the entire novel.
        url = urlsplit(_https(super().build_novel_url(novel)))
        return url._replace(query="", fragment="").geturl()

    def _image_url(self, image: Optional[PageSoup]) -> str:
        if image:
            for attr in ("data-lazy-src", "data-src", "src", "content"):
                if src := image.get(attr):
                    return _https(self.absolute_url(src))
        return ""

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        novel.cover_url = self._image_url(soup.select_one(self.novel_cover_selector)) or (
            self._image_url(soup.select_one('meta[property="og:image"]'))
        )

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = [
            tag.get_text(" ", strip=True) for tag in soup.select(self.novel_tags_selector)
        ]

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        for row in soup.select(".info > div"):
            label = row.select_one("h3")
            if label and label.get_text(strip=True) == "Alternative names:":
                aliases = row.get_text(" ", strip=True).removeprefix("Alternative names:")
                novel.alternative_names = [
                    name.strip() for name in re.split(r"[,，;]", aliases) if name.strip()
                ]
                break
        status = soup.select_one(
            ".info a[href*='/status/'], .m-info .item > [title='Status'] + .right"
        )
        if status:
            novel.status = status.get_text(" ", strip=True)
        super().parse_toc(soup, novel)

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        toc = tag.select_one("#list-chapter")
        if not toc:
            yield from super().select_chapter_tags(tag, novel, volume)
            return

        novel_url = self.build_novel_url(novel)
        if toc.get("data-list-url"):
            pages = self._ajax_chapter_pages(toc, novel_url)
        else:
            pages = self._html_chapter_pages(toc, novel_url)

        seen = set()
        for page, links in enumerate(pages, 1):
            if not links:
                raise LNException(f"NovelFull chapter list page {page} is empty")
            for link in links:
                href = link.get("href")
                if href in seen:
                    raise LNException(f"NovelFull repeated a chapter on list page {page}")
                seen.add(href)
                yield link

    def _html_chapter_pages(self, toc: PageSoup, novel_url: str) -> Iterable[list[PageSoup]]:
        yield toc.select(self._html_chapter_selector)
        last_page = toc.select_one("#total-page[value]")
        if last_page:
            for page in range(2, int(last_page["value"]) + 1):
                soup = self.scraper.get_soup(f"{novel_url}?page={page}")
                yield soup.select(f"#list-chapter {self._html_chapter_selector}")

    def _ajax_chapter_pages(self, toc: PageSoup, novel_url: str) -> Iterable[list[PageSoup]]:
        list_url = _https(urljoin(novel_url, toc["data-list-url"]))
        separator = "&" if "?" in list_url else "?"
        total_pages = int(toc.get("data-total-page") or 1)
        expected = int(toc.get("data-total-chapters") or 0)
        found = 0
        page = 1
        while page <= total_pages:
            links = []
            if page == 1 and toc.get("data-current-page") == "1":
                links = toc.select("#idData > li > a[href]")
            if not links:
                query = urlencode({"novelId": toc["data-novel-id"], "page": page})
                data = self.scraper.get_json(f"{list_url}{separator}{query}")
                if data.get("code") not in (None, 200, "200"):
                    raise LNException(f"NovelFull chapter list failed on page {page}")
                if data.get("page") is not None and int(data["page"]) != page:
                    raise LNException(f"NovelFull returned the wrong chapter list page: {page}")
                soup = PageSoup.create(data.get("html") or "")
                links = soup.select("li > a[href]")
                total_pages = max(total_pages, int(data.get("totalPage") or 0))
                expected = max(expected, int(data.get("totalChapters") or 0))
            found += len(links)
            yield links
            page += 1
        if expected and found != expected:
            raise LNException(f"NovelFull expected {expected} chapters, found {found}")

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.title = (soup.get("title") or soup.get_text(" ", strip=True)).strip()

    def parse_chapter_url(self, soup: PageSoup, chapter: Chapter) -> None:
        super().parse_chapter_url(soup, chapter)
        chapter.url = _https(chapter.url)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return _https(super().build_chapter_url(chapter))

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.body = self.cleaner.extract_contents(soup)
