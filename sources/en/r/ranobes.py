from contextlib import closing
import json
import re
from typing import Any, Iterable, Optional
from urllib.parse import quote_plus, urljoin, urlsplit

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, TextCleaner, Volume
from lncrawl.exceptions import LNException

_NOVEL_PATH = re.compile(r"^/novels/(\d+)-[^/]+\.html$")
_COMMENT_PAGE = re.compile(r"^/novels/page(?:,|%2c)\d+(?:,|%2c)\d+(?:,|%2c)", re.I)
_CHAPTER_PATH = re.compile(r"^/[^/]+-(\d+)/(?:chapter-)?\d+(?:-[^/]+)?\.html$")
_ASSIGNMENT = re.compile(r"\bwindow\.__DATA__\s*=\s*(?=\{)")
_COUNT = re.compile(r"(\d+(?:,\d{3})*)(?:\s+chapters?)?", re.I)
_COVER_BACKGROUND = re.compile(r"""url\(\s*['"]?([^'")]+)""", re.I)


def _https_url(base: str, href: Optional[str]) -> str:
    if not (href := (href or "").strip()):
        return ""
    url = urlsplit(urljoin(base, href))
    if url.scheme not in ("http", "https") or not url.netloc:
        return ""
    return url._replace(scheme="https", fragment="").geturl()


def _image_url(base: str, src: Optional[str]) -> str:
    return _https_url(base, TextCleaner.valid_image_src(src))


def _book_url(base: str, href: str) -> str:
    url = urlsplit(_https_url(base, href))
    path = _COMMENT_PAGE.sub("/novels/", url.path)
    return url._replace(path=path, query="").geturl()


class RanobeLibCrawler(SoupTemplate):
    base_url = [
        "https://ranobes.net/",
    ]
    can_search = True
    strip_reader_ads = True

    search_item_list_selector = ".short-cont"
    novel_title_selector = "h1.title"
    novel_cover_selector = ".r-fullstory-poster .poster img"
    novel_author_selector = (
        '.tag_list a[href*="/authors/"], .info_line a[href*="/author/"], '
        '[itemprop="creator"] a, a[rel="author"]'
    )
    novel_tags_selector = '[itemprop="genre"] a, [itemprop="keywords"] a'
    novel_synopsis_selector = ".moreless__full"
    chapter_body_selector = "#arrticle"

    def initialize(self) -> None:
        self.cleaner.bad_css.update((".free-support", '[id^="adfox_"]'))
        self.cleaner.bad_tag_text_pairs["p"] = re.compile(
            r"\A\s*(?:\[(?:ad|ads|advertisement|sponsored(?: content)?)\]|"
            r"---\s*advertisement\s*---|\*\*\*\s*ad\s*\*\*\*)\s*\Z",
            re.I,
        )

    def build_search_url(self, query: str) -> str:
        return urljoin(self.scraper.origin, f"/search/{quote_plus(query.strip(), safe='')}/")

    def search(self, query: str) -> Iterable[SearchResult]:
        if not query.strip():
            return

        search_url = self.build_search_url(query)
        soup = self.scraper.get_soup(search_url)
        page_url = self.scraper.last_url or search_url
        seen = set()
        for card in soup.select(self.search_item_list_selector):
            heading = card.select_one(".title")
            anchor = heading.select_one("a[href]")
            if not anchor:
                continue
            url = _book_url(page_url, anchor.get("href"))
            match = _NOVEL_PATH.fullmatch(urlsplit(url).path)
            if not match or match[1] in seen:
                continue
            title, aliases = self._titles(anchor, heading)
            if not title:
                continue
            seen.add(match[1])

            metadata: dict[str, Any] = {"alternative_names": aliases}
            if cover := self._cover_url(card, page_url, "img"):
                metadata["cover_url"] = cover
            if author := self._author(card):
                metadata["author"] = author

            status, translation_status, count = self._specs(card)
            if status or translation_status:
                metadata["status"] = status or translation_status
            if count is not None:
                metadata["chapters_count"] = count

            latest = ""
            for chapter in card.select("a[href]"):
                path = urlsplit(chapter.get("href")).path
                chapter_match = _CHAPTER_PATH.fullmatch(path)
                if chapter_match and chapter_match[1] == match[1]:
                    latest = chapter.get("title") or chapter.get_text(" ", strip=True)
                    if latest:
                        metadata["latest_chapter"] = latest
                        break
            info = latest or (
                f"{count} chapters" if count is not None else status or translation_status
            )
            yield SearchResult(title=title, url=url, info=info, metadata=metadata)

    def build_novel_url(self, novel: Novel) -> str:
        return _book_url(self.scraper.origin, novel.url)

    @staticmethod
    def _titles(title: PageSoup, heading: PageSoup) -> tuple[str, list[str]]:
        aliases = []
        for subtitle in heading.select(".subtitle"):
            aliases.extend(subtitle.get_text(" ", strip=True).split("•"))
            subtitle.tag.extract()
        for hidden in title.select("[hidden]"):
            hidden.tag.extract()
        main, *inline_aliases = title.get_text(" ", strip=True).split("•")
        return main.strip(), list(
            dict.fromkeys(name for alias in (*inline_aliases, *aliases) if (name := alias.strip()))
        )

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        heading = soup.select_one(self.novel_title_selector)
        if heading:
            novel.title, novel.alternative_names = self._titles(heading, heading)
        if not novel.title:
            super().parse_title(soup, novel)

    @staticmethod
    def _cover_url(soup: PageSoup, page_url: str, selector: str) -> str:
        for image in soup.select(selector):
            for attr in ("data-lazy-src", "data-src", "src"):
                if url := _image_url(page_url, image.get(attr)):
                    return url
        cover = soup.select_one(".poster figure.cover[style]")
        if cover:
            match = _COVER_BACKGROUND.search(cover.get("style"))
            if match and (url := _image_url(page_url, match[1])):
                return url
        return _image_url(page_url, soup.select_one('meta[property="og:image"]').get("content"))

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = self._cover_url(
            soup, self.scraper.last_url or self.build_novel_url(novel), self.novel_cover_selector
        )
        if cover:
            novel.cover_url = cover

    def _author(self, soup: PageSoup) -> str:
        names = (tag.get_text(" ", strip=True) for tag in soup.select(self.novel_author_selector))
        return ", ".join(dict.fromkeys(filter(None, names)))

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = self._author(soup)
        if not novel.author:
            novel.author = soup.select_one(SoupTemplate.novel_author_selector).get("content") or ""

    @staticmethod
    def _specs(soup: PageSoup) -> tuple[str, str, Optional[int]]:
        status = translation_status = ""
        count = None
        for row in soup.select("li"):
            label, _, value = row.get_text(" ", strip=True).partition(":")
            label, value = label.strip().lower(), value.strip()
            if label == "status in coo":
                status = value
            elif label == "translation status":
                translation_status = value
            elif label in ("chapters", "chapters (translated)", "translated chapters"):
                if match := _COUNT.fullmatch(value):
                    count = int(match[1].replace(",", ""))
        return status, translation_status, count

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        status, translation_status, _ = self._specs(soup.select_one(".r-fullstory-spec"))
        if status or translation_status:
            novel.status = status or translation_status
        if translation_status:
            novel.translation_status = translation_status
        super().parse_toc(soup, novel)

    def parse_chapter_list(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> None:
        book_url = self.build_novel_url(novel)
        match = _NOVEL_PATH.fullmatch(urlsplit(book_url).path)
        if not match:
            raise LNException("Could not extract the Ranobes novel ID from its URL")
        novel.id = match[1]

        page_url = self.scraper.last_url or book_url
        toc_path = f"/chapters/{novel.id}/"
        toc_url = _https_url(page_url, toc_path)
        for anchor in tag.select(".r-fullstory-chapters-foot a[href]"):
            url = _https_url(page_url, anchor.get("href"))
            if urlsplit(url).path.rstrip("/") == toc_path.rstrip("/"):
                toc_url = urljoin(url, toc_path)
                break

        _, toc_url, page_count, first_rows = self._load_toc_page(1, toc_url)
        if type(page_count) is not int or page_count < 1:
            raise LNException(f"Missing Ranobes chapter page count at {toc_url}")

        toc_url = urljoin(toc_url, toc_path)
        chapters: list[Chapter] = []
        seen: set[str] = set()
        consumed_pages = 0

        def validated_rows(url: str, rows: list[dict[str, Any]]) -> Iterable[tuple[str, str]]:
            for row in reversed(rows):
                if not isinstance(row, dict):
                    raise LNException(f"Invalid Ranobes chapter at {url}")
                title = str(row.get("title") or "").strip()
                chapter_url = _https_url(url, row.get("link"))
                if not title or not chapter_url:
                    raise LNException(f"Invalid Ranobes chapter at {url}")
                if chapter_url in seen:
                    raise LNException(f"Ranobes repeated a chapter at {url}")
                seen.add(chapter_url)
                yield title, chapter_url

        def append_rows(rows: Iterable[tuple[str, str]]) -> None:
            for title, chapter_url in rows:
                chapters.append(Chapter(id=len(chapters) + 1, title=title, url=chapter_url))

        # Reserve the newest page before submitting work, but assign its IDs last.
        newest = list(validated_rows(toc_url, first_rows))
        remaining_pages = range(page_count, 1, -1)
        fetched = self.taskman.resolve_ordered_bounded(
            remaining_pages,
            lambda number: self.taskman.submit_task(
                self._load_toc_page, number, f"{toc_url}page/{number}/"
            ),
            desc="Chapters",
            unit="page",
        )
        with closing(fetched):
            for _expected, (_, url, reported_count, rows) in fetched:
                if reported_count is not None and reported_count != page_count:
                    raise LNException(f"Ranobes chapter pagination changed at {url}")
                append_rows(validated_rows(url, rows))
                consumed_pages += 1

        append_rows(newest)
        consumed_pages += 1
        if consumed_pages != page_count:
            raise LNException("Incomplete Ranobes chapter list")

        novel.chapters = chapters
        novel.chapters_count = len(chapters)
        novel.latest_chapter = chapters[-1].title

    def _load_toc_page(
        self, number: int, url: str
    ) -> tuple[int, str, Optional[int], list[dict[str, Any]]]:
        soup = self.scraper.get_soup(url)
        try:
            if number == 1:
                final_url = _https_url(url, self.scraper.last_url)
                if urlsplit(final_url).path.rstrip("/") == urlsplit(url).path.rstrip("/"):
                    url = final_url
            for script in soup.select("script"):
                text = script.text
                if match := _ASSIGNMENT.search(text):
                    try:
                        data, _ = json.JSONDecoder().raw_decode(text, match.end())
                    except json.JSONDecodeError as exc:
                        raise LNException(f"Invalid Ranobes chapter data at {url}") from exc
                    if not isinstance(data, dict):
                        raise LNException(f"Invalid Ranobes chapter data at {url}")
                    chapters = data.get("chapters")
                    if isinstance(chapters, list) and chapters:
                        return number, url, data.get("pages_count"), chapters
                    break
            raise LNException(f"No Ranobes chapter data at {url}")
        finally:
            soup.decompose()

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for image in soup.select("img"):
            for attr in ("data-lazy-src", "data-src", "src"):
                if url := _image_url(chapter.url, image.get(attr)):
                    image.tag[attr] = url
        super().parse_chapter_body(soup, chapter)
