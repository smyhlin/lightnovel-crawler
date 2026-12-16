from collections.abc import Iterator
import re
from urllib.parse import parse_qs, quote_plus, urldefrag, urljoin, urlsplit, urlunsplit

from lncrawl.core import Chapter, Crawler, Novel, SearchResult

_CHAPTER_HEADING = re.compile(r"chapter\s+\d", re.I)
_STATUS = re.compile(
    r"(ongoing|completed|(?:on )?hiatus|dropped|cancelled|canceled)(?:\s+status)?", re.I
)
_AUTHOR_SELECTOR = '[itemprop="author"], .author .property-item > span, .author a'


def _text(tag) -> str:
    return tag.get_text(" ", strip=True) if tag else ""


def _url(base: str, href: str) -> str:
    url, _ = urldefrag(urljoin(base, href.strip()))
    return "https://" + url[7:] if url.startswith("http://") else url


def _status(soup) -> str:
    for tag in soup.select(".header-stats > span, .ongoing, .completed, .status"):
        match = _STATUS.fullmatch(_text(tag))
        if match:
            return match[1]
    return ""


class NovelFireCrawler(Crawler):
    search_url = "https://novelfire.net/search?keyword={}&type=title"
    base_url = ["https://novelfire.net/"]
    can_search = True
    request_rate_limit = 1
    strip_reader_ads = True

    def search(self, query: str) -> Iterator[SearchResult]:
        search_url = self.search_url.format(quote_plus(query))
        soup = self.scraper.get_soup(search_url)

        for item in soup.select(".novel-list .novel-item"):
            link = item.select_one(":scope > a[href], h4 a[href]")
            if not link:
                continue
            url = _url(search_url, link["href"])
            if not re.fullmatch(r"/book/[^/]+/?", urlsplit(url).path):
                continue
            title = link.get("title", "").strip() or _text(item.select_one("h4")) or _text(link)
            if not title:
                continue

            icon = item.select_one(".icon-book-open")
            count_text = (_text(icon) or _text(icon.tag.parent)) if icon else ""
            count = re.fullmatch(r"(\d+(?:,\d{3})*)(?:\s+chapters?)?", count_text, re.I)
            latest = _text(item.select_one('a[href*="/chapter-"]'))
            cover = self._cover(item, url, ".novel-cover img")
            rank_icon = item.select_one(".icon-crown")
            rank = (_text(rank_icon) or _text(rank_icon.tag.parent)) if rank_icon else ""
            metadata = {
                "author": _text(item.select_one(_AUTHOR_SELECTOR)),
                "cover_url": cover,
                "latest_chapter": latest,
                "status": _status(item),
            }
            info = []
            if count:
                metadata["chapter_count"] = int(count[1].replace(",", ""))
                info.append(f"{count[1]} Chapters")
            if rank:
                info.append(rank)
            yield SearchResult(
                title=title,
                url=url,
                info=" | ".join(info),
                **{key: value for key, value in metadata.items() if value != ""},
            )

    def read_novel(self, novel: Novel) -> None:
        parts = urlsplit(_url(self.base_url[0], novel.url))
        book_url = urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))
        soup = self.scraper.get_soup(book_url)

        novel.title = (
            _text(soup.select_one("h1.novel-title") or soup.select_one("h1")) or novel.title
        )
        novel.author = _text(soup.select_one(_AUTHOR_SELECTOR)) or novel.author
        cover = self._cover(soup, book_url, ".cover img") or novel.cover_url
        novel.cover_url = _url(book_url, cover) if cover else ""
        novel.language = self.language
        novel.is_mtl = self.has_mtl
        novel.is_manga = self.has_manga
        novel.tags = list(
            dict.fromkeys(
                text for tag in soup.select(".categories .property-item") if (text := _text(tag))
            )
        )

        summary = soup.select_one(".summary .content")
        if summary:
            for control in summary.select(".expand"):
                control.decompose()
            novel.synopsis = "\n".join(
                text for p in summary.select("p") if (text := _text(p))
            ) or _text(summary)
        if not novel.synopsis:
            description = soup.select_one('meta[property="og:description"]')
            if description:
                novel.synopsis = description.get("content", "").strip()

        aliases = {}
        for tag in soup.select(
            '.alternative-title, .alternative-titles, .alternative-names, [itemprop="alternateName"]'
        ):
            text = tag.get("content") or tag.get_text("\n", strip=True)
            text = re.sub(r"^alternative (?:titles?|names?)\s*:?\s*", "", text, flags=re.I)
            for name in re.split(r"\s*[;|\n]\s*", text):
                if name and name.casefold() != novel.title.casefold():
                    aliases.setdefault(name.casefold(), name)
        novel.aliases = list(aliases.values())
        novel.status = _status(soup)

        novel.chapters = []
        novel.volumes = []
        self._read_toc(novel, f"{book_url}/chapters")
        novel.chapter_count = len(novel.chapters)
        novel.latest_chapter = novel.chapters[-1].title if novel.chapters else ""

    @staticmethod
    def _cover(soup, base: str, selector: str) -> str:
        img = soup.select_one(selector)
        src = img.get("data-src") if img else ""
        if not src:
            meta = soup.select_one('meta[property="og:image"]')
            src = meta.get("content") if meta else ""
        if not src and img:
            src = img.get("src")
        return _url(base, src) if src else ""

    def _read_toc(self, novel: Novel, url: str) -> None:
        seen_pages: set[str] = set()
        seen_chapters: set[str] = set()
        while url and url not in seen_pages:
            seen_pages.add(url)
            soup = self.scraper.get_soup(url)
            volume = len(novel.volumes) + 1
            for link in soup.select("ul.chapter-list li a[href]"):
                href = link["href"].strip()
                if not href or href.startswith(("#", "?")):
                    continue
                chapter_url = _url(url, href)
                if chapter_url in seen_chapters:
                    continue
                seen_chapters.add(chapter_url)
                title = link.get("title", "").strip() or _text(link)
                novel.add_chapter(
                    volume=volume,
                    url=chapter_url,
                    title=title or f"Chapter {len(novel.chapters) + 1}",
                )
            if novel.chapters and novel.chapters[-1].volume == volume:
                novel.add_volume()
            next_page = soup.select_one('a[rel="next"][href]')
            if next_page:
                url = _url(url, next_page["href"])
            else:
                url = self._next_numbered_page(soup, url)

    @staticmethod
    def _next_numbered_page(soup, url: str) -> str:
        current = int(parse_qs(urlsplit(url).query).get("page", ["1"])[0])
        page = current + 1
        for link in soup.select(".pagination a[href]"):
            next_url = _url(url, link["href"])
            if parse_qs(urlsplit(next_url).query).get("page") == [str(page)]:
                return next_url
        return ""

    def download_chapter(self, chapter: Chapter) -> None:
        url = _url(self.base_url[0], chapter.url)
        soup = self.scraper.get_soup(url)
        contents = (
            soup.select_one("#content")
            or soup.select_one(".chapter-content, .cha-content, .cha-words")
            or soup.select_one("div.content")
        )
        if contents:
            for ad in contents.tag.select(
                ".free-support-top, .nf-ads, [id^='pf-'], iframe, ins, object, embed"
            ):
                if not ad.decomposed:
                    ad.decompose()
            for ad in contents.tag.find_all(
                lambda tag: tag.name.startswith("nf") and len(tag.name) > 5
            ):
                if not ad.decomposed:
                    ad.decompose()

            # An ancestor can contain both the title and the entire story.
            # Remove only a leading heading, never its wrapper or a prose paragraph.
            first_text = next((text for text in contents.tag.strings if text.strip()), None)
            if first_text is not None:
                heading = first_text.find_parent(["h1", "h2", "h3", "h4", "h5", "h6"])
                if heading is not None and _CHAPTER_HEADING.match(_text(heading)):
                    heading.decompose()

        chapter.body = self.cleaner.extract_contents(contents)
