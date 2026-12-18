# -*- coding: utf-8 -*-
import logging
import urllib.parse

from lncrawl.core import Chapter, LegacyCrawler, SearchResult, Volume

logger = logging.getLogger(__name__)


class CzBooksCrawler(LegacyCrawler):
    base_url = ["https://czbooks.net/"]
    has_manga = False
    has_mtl = False

    def initialize(self):
        self.parser = "html.parser"

    def search_novel(self, query):
        encoded = urllib.parse.quote(query.strip())
        soup = self.get_soup(f"https://czbooks.net/s/{encoded}?q={encoded}", encoding="utf-8")
        results = []
        for item in soup.select("div.novel-item-wrapper"):
            link = item.select_one("div.novel-item-title a, div.novel-item-cover-wrapper a")
            if not link or not link.get("href"):
                continue
            title_el = item.select_one("div.novel-item-title") or link
            author_el = item.select_one("div.novel-item-author")
            url = link["href"]
            if url.startswith("//"):
                url = "https:" + url
            else:
                url = self.absolute_url(url)
            results.append(
                SearchResult(
                    title=title_el.get_text(strip=True),
                    url=url,
                    info=author_el.get_text(strip=True) if author_el else "",
                )
            )
        return results

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url, encoding="utf-8")
        title_el = soup.select_one("span.title, h1")
        assert title_el, "No novel title"
        self.novel_title = title_el.get_text(strip=True).strip("《》")

        img = soup.select_one("div.thumbnail img")
        if img and img.get("src"):
            src = img["src"]
            self.novel_cover = ("https:" + src) if src.startswith("//") else self.absolute_url(src)

        author_el = soup.select_one("span.author a, span.author")
        if author_el:
            self.novel_author = author_el.get_text(strip=True).replace("作者:", "").strip()

        intro_el = soup.select_one("div.description")
        if intro_el:
            self.novel_synopsis = intro_el.get_text(strip=True)

        for a in soup.select("ul.chapter-list li a, ul#chapter-list li a"):
            href = a.get("href")
            if not href:
                continue
            url = ("https:" + href) if href.startswith("//") else self.absolute_url(href)
            chap_id = len(self.chapters) + 1
            vol_id = 1 + (chap_id - 1) // 100
            if (chap_id - 1) % 100 == 0:
                self.volumes.append(Volume(id=vol_id))
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    volume=vol_id,
                    title=a.get_text(strip=True),
                    url=url,
                )
            )

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter.url, encoding="utf-8")
        body = soup.select_one("div.content")
        if not body:
            return ""
        for bad in body.select("script, style, .ad"):
            bad.decompose()
        return self.cleaner.extract_contents(body)
