# -*- coding: utf-8 -*-
import logging
import re
import urllib.parse

from lncrawl.core import Chapter, LegacyCrawler, SearchResult, Volume

logger = logging.getLogger(__name__)


class TwkanCrawler(LegacyCrawler):
    base_url = ["https://www.twkan.cc/", "https://twkan.cc/"]
    has_manga = False
    has_mtl = False
    request_rate_limit = 2

    def initialize(self):
        self.parser = "html.parser"

    def search_novel(self, query):
        encoded = urllib.parse.quote(query.strip())
        soup = self.get_soup(f"https://www.twkan.cc/search/{encoded}/1.html", encoding="utf-8")
        results = []
        seen = set()
        for a in soup.select('a[href*="/book/"]'):
            href = a.get("href", "")
            if not re.search(r"/book/[A-Za-z0-9]+\.html$", href):
                continue
            url = self.absolute_url(href)
            title = a.get_text(strip=True)
            if not title or url in seen:
                continue
            seen.add(url)
            results.append(SearchResult(title=title, url=url))
        return results

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url, encoding="utf-8")
        title_el = soup.select_one("h1.booktitle, h1")
        assert title_el, "No novel title"
        self.novel_title = title_el.get_text(strip=True)

        m_id = re.search(r"/book/([A-Za-z0-9]+)\.html", self.novel_url)
        book_id = m_id.group(1) if m_id else ""

        toc_url = f"https://www.twkan.cc/chapter/{book_id}.html" if book_id else self.novel_url
        toc_soup = soup
        if book_id and soup.select_one(f'a[href*="/chapter/{book_id}.html"]'):
            try:
                toc_soup = self.get_soup(toc_url, encoding="utf-8")
            except Exception as e:
                logger.warning("twkan toc fetch failed: %s", e)

        seen = set()
        for a in toc_soup.select(f'a[href*="/chapter/{book_id}/"]' if book_id else 'a[href*="/chapter/"]'):
            href = a.get("href", "")
            if not re.search(r"/chapter/[^/]+/[^/]+\.html$", href):
                continue
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)
            chap_id = len(self.chapters) + 1
            vol_id = 1 + (chap_id - 1) // 100
            if (chap_id - 1) % 100 == 0:
                self.volumes.append(Volume(id=vol_id))
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    volume=vol_id,
                    title=a.get_text(strip=True) or f"Chapter {chap_id}",
                    url=url,
                )
            )

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter.url, encoding="utf-8")
        body = soup.select_one("div#content.readcontent, div#content")
        if not body:
            return ""
        for bad in body.select("script, style, .ad"):
            bad.decompose()
        return self.cleaner.extract_contents(body)
