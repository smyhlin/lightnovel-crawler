from contextlib import closing
import re
from typing import Iterable, Optional
from urllib.parse import urlencode, urljoin, urlsplit

from scraper import PageSoup

from lncrawl.core import SoupTemplate
from lncrawl.core.models import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException


class FreewebnovelCrawler(SoupTemplate):
    base_url = [
        "https://freewebnovel.com/",
        "https://freewebnovel.org/",
        "https://freewebnovel.net/",
    ]
    request_rate_limit = 2
    can_search = True
    strip_reader_ads = True

    novel_title_selector = ".m-desc h1.tit"
    novel_cover_selector = ".m-imgtxt img"
    novel_author_selector = ".m-imgtxt a[href*='/author/']"
    novel_tags_selector = ".m-imgtxt a[href*='/genre/'], .m-imgtxt a[href*='/genres-novel/']"
    novel_synopsis_selector = ".m-desc .txt .inner"
    chapter_list_selector = "#idData li > a[href]"

    def initialize(self) -> None:
        self.cleaner.bad_css.update({".reader-ad-skip", ".fnw-content-state--reader-inline"})
        self.cleaner.bad_tags.add("subtxt")

    def search(self, query: str) -> Iterable[SearchResult]:
        origin = self.scraper.origin
        if urlsplit(origin).hostname == "freewebnovel.org":
            path, parameter = "search/", "searchkey"
        else:
            path, parameter = "search", "keyword"
        url = urljoin(origin, f"{path}?{urlencode({parameter: query})}")
        seen = set()

        while url:
            soup = self.scraper.get_soup(url)
            for card in soup.select(".col-content .ss-custom .li > .con"):
                link = card.select_one(".txt h3 a[href]")
                if not link:
                    continue
                book_url = urljoin(url, link.get_attr("href"))
                if book_url in seen:
                    continue
                seen.add(book_url)
                cover = card.select_one(".pic img")
                latest = card.select_one("a.chapter[href]")
                info = latest.get_text(" ", strip=True)
                count = re.search(r"([\d,]+)\s+chapters?\b", info, re.I)
                title = latest.get_attr("title")
                # The .net card uses the count as its tooltip, not the chapter title.
                if not title or re.fullmatch(r"[\d,]+\s+chapters?", title.strip(), re.I):
                    number = re.search(r"/chapter-(\d+)(?:[-.]|$)", latest.get_attr("href"))
                    title = f"Chapter {number[1]}" if number else ""

                metadata = {
                    "alternative_names": [],
                    "cover_url": urljoin(url, cover.get_attr("data-src") or cover.get_attr("src"))
                    if cover
                    else "",
                }
                if count:
                    metadata["chapters_count"] = int(count[1].replace(",", ""))
                if title:
                    metadata["latest_chapter"] = title
                if info.casefold().startswith("full"):
                    metadata["status"] = "Completed"
                yield SearchResult(
                    title=link.get_text(" ", strip=True),
                    url=book_url,
                    info=info,
                    metadata=metadata,
                )

            url = next(
                (
                    urljoin(url, link.get_attr("href"))
                    for link in soup.select('a[href*="page="]')
                    if link.get_text(strip=True) == ">>"
                ),
                "",
            )

    def _source_url(self, url: str) -> str:
        parts = urlsplit(urljoin(self.scraper.origin, url))
        host = parts.netloc[4:] if parts.netloc.startswith("www.") else parts.netloc
        return parts._replace(scheme="https", netloc=host).geturl()

    def build_novel_url(self, novel: Novel) -> str:
        return urlsplit(self._source_url(novel.url))._replace(query="", fragment="").geturl()

    def read_novel(self, novel: Novel) -> None:
        novel.url = self.build_novel_url(novel)
        soup = self.scraper.get_soup(novel.url)
        novel.language = novel.language or self.language
        self.parse_title(soup, novel)
        self.parse_cover(soup, novel)
        self.parse_authors(soup, novel)
        self.parse_tags(soup, novel)
        self.parse_summary(soup, novel)
        status = soup.select_one('.m-imgtxt [title="Status"] + .right').get_text(" ", strip=True)
        if status:
            novel.status = "Ongoing" if status.casefold() == "ongoing" else status
        novel.volumes = []
        novel.chapters = []
        self.parse_toc(soup, novel)
        novel.chapters_count = len(novel.chapters)
        if novel.chapters:
            novel.latest_chapter = novel.chapters[-1].title

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        rendered = tag.select(self.chapter_list_selector)
        pager = tag.select_one("#list-chapter, #indexListPage")
        total_chapters = int(pager.get_attr("data-total-chapters") or 0)
        total_pages = int(pager.get_attr("data-total-page") or 1)
        page_size = int(pager.get_attr("data-page-size") or 40)
        current_page = int(pager.get_attr("data-current-page") or 1)
        list_path = pager.get_attr("data-list-url")

        if not pager:
            # The .org mirror publishes the same pager fields in its inline script.
            for script in tag.select("script"):
                text = script.get_text()
                if "chapterPagination" not in text:
                    continue
                fields = {
                    name: int(value)
                    for name, value in re.findall(
                        r"(currentPage|pageSize|totalPage|totalChapters)\s*:\s*(\d+)", text
                    )
                }
                total_chapters = fields.get("totalChapters", 0)
                total_pages = fields.get("totalPage", 1)
                page_size = fields.get("pageSize", 40)
                current_page = fields.get("currentPage", 1)
                break
            else:
                total_pages = max(len(tag.select("#indexselect option")), 1)

        if total_pages == 1 and (not total_chapters or len(rendered) == total_chapters):
            yield from rendered
            return

        book_url = self.build_novel_url(novel)
        if list_path:
            endpoint = urljoin(book_url, list_path)
            params = {"novelId": pager.get_attr("data-novel-id")}
        else:
            endpoint = book_url
            params = {"ajax": "chapters"}
            if total_chapters > page_size:
                # .com and .org accept larger pages; .net fixes pageSize at 40.
                page_size = 200
                total_pages = (total_chapters + page_size - 1) // page_size
                current_page = 0

        seen = set()

        def emit_links(page: int, links: list[PageSoup]) -> Iterable[PageSoup]:
            if not links:
                raise LNException(f"Chapter list page {page} is empty")
            added = 0
            for link in links:
                href = link.get_attr("href")
                if href not in seen:
                    seen.add(href)
                    added += 1
                    yield link
            if added == 0 and not total_chapters:
                raise LNException(f"Chapter list page {page} repeated chapters")

        def parse_page_response(page: int, response) -> list[PageSoup]:
            try:
                try:
                    data = response.json()
                except Exception as exc:
                    raise LNException(f"Malformed chapter list page {page}") from exc
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
            if (
                not isinstance(data, dict)
                or data.get("code", 200) != 200
                or not data.get("html")
                or int(data.get("page", page)) != page
                or int(data.get("pageSize", page_size)) != page_size
            ):
                raise LNException(f"Failed to fetch chapter list page {page}")
            if (data.get("totalPage") is not None and int(data["totalPage"]) != total_pages) or (
                total_chapters
                and data.get("totalChapters") is not None
                and int(data["totalChapters"]) != total_chapters
            ):
                raise LNException(f"Chapter list pagination changed at page {page}")
            html = data["html"]
            del data
            return self.scraper.make_soup(html).select("a[href]")

        has_rendered = bool(rendered) and 1 <= current_page <= total_pages
        pages_to_fetch = [
            page
            for page in range(1, total_pages + 1)
            if not (has_rendered and page == current_page)
        ]

        if has_rendered and current_page == 1:
            yield from emit_links(1, rendered)

        fetched = self.taskman.resolve_ordered_bounded(
            pages_to_fetch,
            lambda page: self.taskman.submit_task(
                self.scraper.get,
                url=f"{endpoint}?{urlencode(dict(params, page=page, pageSize=page_size))}",
            ),
            desc="TOC",
            unit="page",
        )
        emitted_rendered = has_rendered and current_page == 1
        with closing(fetched):
            for page, response in fetched:
                if has_rendered and not emitted_rendered and page > current_page:
                    yield from emit_links(current_page, rendered)
                    emitted_rendered = True
                links = parse_page_response(page, response)
                del response
                yield from emit_links(page, links)
                del links
        if has_rendered and not emitted_rendered:
            yield from emit_links(current_page, rendered)

        if len(seen) < total_chapters:
            raise LNException(f"Incomplete chapter list: got {len(seen)} of {total_chapters}")

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        return Chapter(
            id=chapter_id,
            title=soup.get_attr("title") or soup.get_text(" ", strip=True),
            url=self._source_url(soup.get_attr("href")),
        )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self._source_url(chapter.url))
        body = soup.select_one(".m-read #article, .m-read #chapter-content")
        if not body:
            raise LNException("Chapter body not found")
        heading = body.select_one(":scope > h4:first-child")
        reader_title = soup.select_one(".m-read .top .chapter").get_text(" ", strip=True)
        if heading and heading.get_text(" ", strip=True) == reader_title:
            heading.tag.decompose()
        self.parse_chapter_body(body, chapter)
