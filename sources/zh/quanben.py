# -*- coding: utf-8 -*-
import json
import logging
import random
import re
import urllib.parse

from lncrawl.core import Chapter, LegacyCrawler, SearchResult, Volume

logger = logging.getLogger(__name__)

_STATIC_CHARS = "PXhw7UT1B0a9kQDKZsjIASmOezxYG4CHo5Jyfg2b8FLpEvRr3WtVnlqMidu6cN"


def _encode_cb(text: str) -> str:
    out = []
    for ch in text:
        idx = _STATIC_CHARS.find(ch)
        mapped = ch if idx == -1 else _STATIC_CHARS[(idx + 3) % 62]
        out.append(random.choice(_STATIC_CHARS))
        out.append(mapped)
        out.append(random.choice(_STATIC_CHARS))
    return "".join(out)


class QuanbenCrawler(LegacyCrawler):
    base_url = ["https://www.quanben.io/"]
    has_manga = False
    has_mtl = False

    def initialize(self):
        self.parser = "html.parser"

    def search_novel(self, query):
        encoded = urllib.parse.quote_plus(query.strip())
        soup = self.get_soup(f"{self.scraper.origin}index.php?c=book&a=search&keywords={encoded}")
        results = []
        for card in soup.select("div.list2"):
            link = card.select_one("h3 a")
            if not link or not link.get("href"):
                continue
            author_el = card.select_one("span[itemprop='author']")
            author = author_el.get_text(strip=True) if author_el else ""
            results.append(
                SearchResult(
                    title=link.get_text(strip=True),
                    url=self.absolute_url(link["href"]),
                    info=f"Author: {author}" if author else "",
                )
            )
        return results

    def read_novel_info(self):
        base = self.novel_url.rstrip("/")
        if base.endswith("/list.html"):
            base = base[: -len("/list.html")]
        list_url = f"{base}/list.html"
        soup = self.get_soup(list_url)

        title_el = soup.select_one("h1[itemprop='name'], h1")
        assert title_el, "No novel title"
        self.novel_title = title_el.get_text(strip=True)

        img = soup.select_one("div.list2 img, img[itemprop='image']")
        if img and img.get("src"):
            self.novel_cover = self.absolute_url(img["src"])

        author_el = soup.select_one("span[itemprop='author']")
        if author_el:
            self.novel_author = author_el.get_text(strip=True)

        desc_el = soup.select_one("p[itemprop='description']")
        if desc_el:
            self.novel_synopsis = desc_el.get_text(strip=True)

        seen_urls = set()
        raw_chapters = []

        def add_link(href: str, title: str):
            url = self.absolute_url(href)
            if url not in seen_urls and re.search(r"/\d+\.html$", url):
                seen_urls.add(url)
                raw_chapters.append((url, title.strip()))

        for a in soup.select("ul.list3 li a, li[itemprop='itemListElement'] a"):
            if a.get("href"):
                add_link(a["href"], a.get_text(strip=True))

        # Load middle hidden chapters via JSONP endpoint if present
        m_book = re.search(r"book_id\s*[:=]\s*['\"]?(\d+)", str(soup))
        if m_book:
            book_id = m_book.group(1)
            cb = "jQuery" + str(random.randint(100000, 999999))
            b_param = _encode_cb(cb)
            jsonp_url = (
                f"{self.scraper.origin}index.php?c=book&a=list.jsonp"
                f"&callback={cb}&book_id={book_id}&b={b_param}"
            )
            try:
                resp = self.get_response(jsonp_url)
                m_json = re.search(r"\((\{.*\})\)", resp.text, re.S)
                if m_json:
                    payload = json.loads(m_json.group(1))
                    frag = self.make_soup(payload.get("content", ""))
                    for a in frag.select("a[href]"):
                        add_link(a["href"], a.get_text(strip=True))
            except Exception as e:
                logger.warning("quanben list.jsonp failed: %s", e)

        raw_chapters.sort(key=lambda item: int(re.search(r"/(\d+)\.html$", item[0]).group(1)))
        for idx, (url, title) in enumerate(raw_chapters, start=1):
            vol_id = 1 + (idx - 1) // 100
            if (idx - 1) % 100 == 0:
                self.volumes.append(Volume(id=vol_id))
            self.chapters.append(
                Chapter(id=idx, volume=vol_id, title=title or f"Chapter {idx}", url=url)
            )

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter.url)
        content = soup.select_one("div#content")
        if not content:
            return ""
        for bad in content.select("script, style, span#ad, .ad"):
            bad.decompose()
        return self.cleaner.extract_contents(content)
