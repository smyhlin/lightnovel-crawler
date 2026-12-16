"""NovelBin's Civic catalogue and public reader API."""

from html import unescape
from operator import itemgetter
from typing import Iterable
from urllib.parse import urljoin, urlsplit

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException


def _book_slug(url: str) -> str:
    parts = urlsplit(url).path.split("/", 3)
    if len(parts) < 3 or parts[1] != "book" or not parts[2]:
        raise LNException("Expected a NovelBin book URL")
    return parts[2]


def _text(value: str) -> str:
    return unescape(value).strip()


class NovelbinCcCrawler(SoupTemplate):
    base_url = ["https://novelbin.cc/"]
    can_search = True
    request_rate_limit = 1
    strip_reader_ads = True

    novel_title_selector = ".civic-detail-summary h1"
    novel_cover_selector = ".civic-cover-frame img"
    novel_author_selector = ".civic-detail-summary .civic-author"
    novel_synopsis_selector = ".civic-synopsis"
    chapter_body_selector = "#chr-content"

    def _url(self, path: str) -> str:
        url = urljoin(self.scraper.origin, path)
        return "https:" + url[5:] if url.startswith("http:") else url

    def search(self, query: str) -> Iterable[SearchResult]:
        result = self.scraper.get_json(self._url("search/api"), params={"keyword": query})
        if not result.get("success"):
            raise LNException("NovelBin search failed")
        for hit in result["hits"]:
            title = _text(hit["articlename"])
            latest = _text(hit.get("lastchapter") or "")
            metadata = {
                # The catalogue records use the same slug in their cover image URLs.
                "cover_url": self._url(f"files/image/{hit['url_slug']}.jpg"),
                "author": _text(hit.get("author") or ""),
                "latest_chapter": latest,
                "alternative_names": [],
                "genres": hit.get("genres") or [],
            }
            if hit.get("fullflag") in (0, 1):
                metadata["status"] = "Completed" if hit["fullflag"] == 1 else "Ongoing"
            yield SearchResult(
                title=title, url=self._url(hit["book_url"]), info=latest, metadata=metadata
            )

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        novel.url = self._url(f"book/{_book_slug(novel.url)}/")
        return self.scraper.get_soup(novel.url)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        image = soup.select_one(self.novel_cover_selector)
        path = image.get("data-src") or image.get("src") if image else ""
        if not path:
            meta = soup.select_one('meta[property="og:image"]')
            path = meta.get("content") if meta else ""
        if path:
            novel.cover_url = self._url(path)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        links = soup.select(".civic-detail-summary .civic-taxonomy-links a, .civic-tag-links a")
        novel.tags = list(
            dict.fromkeys(link.get_text(" ", strip=True).lstrip("#") for link in links)
        )

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        status = soup.select_one('meta[property="og:novel:status"]')
        if status:
            novel.status = status["content"]

        expected = 0
        for label in soup.select(".civic-fact-grid dt"):
            if label.get_text(strip=True) == "Chapters":
                count = label.find_next_sibling("dd").get_text(strip=True).replace(",", "")
                expected = int(count)
                break

        # The book page lists only a preview; the reader's chapter drawer loads the full ledger.
        result = self.scraper.get_json(
            self._url("ajax/chapter-list"), params={"slug": _book_slug(novel.url)}
        )
        chapters = result.get("chapters") if result.get("success") else None
        if not chapters or len(chapters) < expected:
            found = len(chapters) if chapters else 0
            raise LNException(
                f"Incomplete NovelBin chapter list: expected {expected}, found {found}"
            )

        if any(chapter["index"] != index for index, chapter in enumerate(chapters, 1)):
            chapters.sort(key=itemgetter("index"))
        seen = set()
        for index, chapter in enumerate(chapters, 1):
            url = self._url(chapter["url"])
            if chapter["index"] != index or url in seen:
                raise LNException(f"Invalid NovelBin chapter at position {index}")
            seen.add(url)
            novel.add_chapter(title=_text(chapter["title"]), url=url)
        novel.chapter_count = len(chapters)
        novel.latest_chapter = novel.chapters[-1].title

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self._url(chapter.url)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.body = self.cleaner.extract_contents(soup)
        if not chapter.body:
            raise LNException("NovelBin chapter content not found")
