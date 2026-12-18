import re
from urllib.parse import urlencode, urljoin, urlsplit

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.novelfull import NovelFullTemplate


def _https_url(base: str, path: str) -> str:
    url = urljoin(base, path)
    return "https:" + url[5:] if url.startswith("http:") else url


def _cover(base: str, image: PageSoup) -> str:
    if image:
        for attr in ("data-lazy-src", "data-src", "src", "content"):
            if path := image.get(attr):
                return _https_url(base, path)
    return ""


class NovelbinCrawler(NovelFullTemplate):
    base_url = ["https://novelbin.com/", "https://novelbin.cc/"]
    can_search = True
    request_rate_limit = 0.99
    strip_reader_ads = True

    novel_author_selector = (
        f"{NovelFullTemplate.novel_author_selector}, .info a[href*='/novelbin-author/']"
    )
    _chapter_anchor_selector = ".list-chapter li a[href]"

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        row = soup.find_parent(class_="row")
        origin = self.scraper.origin
        metadata = {"alternative_names": []}
        info = ""
        if row:
            if cover := _cover(origin, row.select_one("img.cover, .pic img")):
                metadata["cover_url"] = cover
            if author := row.select_one(".author"):
                metadata["author"] = author.get_text(" ", strip=True)
            if row.select_one(".label-full"):
                metadata["status"] = "Completed"
            elif status := row.select_one(".chapter .s2"):
                metadata["status"] = status.get_text(" ", strip=True)

            count = row.select_one(".chapter .s1, span.chapter")
            if count:
                info = count.get_text(" ", strip=True)
                match = re.fullmatch(r"([\d,]+)\s+chapters?", info, re.IGNORECASE)
                if match:
                    metadata["chapters_count"] = int(match[1].replace(",", ""))
                elif info:
                    metadata["latest_chapter"] = info

            if latest := row.select_one(".text-info a[href*='/chapter']"):
                info = latest.get("title") or latest.get_text(" ", strip=True)
                metadata["latest_chapter"] = info

        return SearchResult(
            title=self.parse_search_item_title(soup).strip(),
            url=_https_url(origin, soup["href"]),
            info=info,
            metadata=metadata,
        )

    def build_novel_url(self, novel: Novel) -> str:
        url = urlsplit(_https_url(self.scraper.origin, novel.url))
        return url._replace(query="", fragment="").geturl()

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        novel.cover_url = _cover(novel.url, soup.select_one(self.novel_cover_selector)) or _cover(
            novel.url, soup.select_one('meta[property="og:image"]')
        )

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        if status := soup.select_one(".info a[href*='/status/']"):
            novel.status = status.get_text(" ", strip=True)
        for row in soup.select(".info > div"):
            label = row.select_one("h3")
            if label and label.get_text(strip=True) == "Alternative names:":
                names = row.get_text(" ", strip=True).removeprefix("Alternative names:")
                novel.alternative_names = [
                    name.strip() for name in re.split(r"[,，;]", names) if name.strip()
                ]
                break

        if rating := soup.select_one("#rating[data-novel-id]"):
            novel_id = rating["data-novel-id"]
            endpoint = (
                "chapter-option"
                if self.scraper.origin == self.base_url[0] and novel_id.isdecimal()
                else "chapter-archive"
            )
            query = urlencode({"novelId": novel_id})
            soup = self.scraper.get_soup(f"{self.scraper.origin}ajax/{endpoint}?{query}")
            items = soup.select(f"{self._chapter_anchor_selector}, select option[value]")
        else:
            items = soup.select(self._chapter_anchor_selector)

        novel_url = self.build_novel_url(novel).rstrip("/") + "/"
        book_path = urlsplit(novel_url).path
        seen = set()
        for item in items:
            path = item.get("href") or item.get("value")
            if not path or path.startswith(("#", "?")):
                continue
            if item.name == "option" and not path.startswith(
                ("/", "http://", "https://", "chapter-")
            ):
                continue  # Not a chapter option (e.g. the reader's theme picker).
            url = _https_url(novel_url, path)
            if not urlsplit(url).path.startswith(book_path) or url in seen:
                continue
            seen.add(url)
            title = item.get("title") or item.get_text(" ", strip=True)
            novel.add_chapter(title=title, url=url)

        if not novel.chapters:
            raise LNException("NovelBin chapter list is empty")
        novel.chapter_count = len(novel.chapters)
        novel.latest_chapter = novel.chapters[-1].title

    def build_chapter_url(self, chapter: Chapter) -> str:
        return _https_url(self.scraper.origin, chapter.url)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.body = self.cleaner.extract_contents(soup)
        if not chapter.body:
            raise LNException("NovelBin chapter content not found")
