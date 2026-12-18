# -*- coding: utf-8 -*-
import logging

from lncrawl.core import Chapter, LegacyCrawler, SearchResult, Volume

logger = logging.getLogger(__name__)


class UukanshuCC(LegacyCrawler):
    base_url = ["https://uukanshu.cc/"]
    has_manga = False
    has_mtl = False

    def initialize(self):
        self.parser = "html.parser"

    def search_novel(self, query):
        origin = "https://uukanshu.cc"
        resp = self.post_response(
            f"{origin}/search",
            data={
                "searchtype": "all",
                "searchkey": query.strip(),
                "action": "login",
                "submit": "",
            },
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": origin,
                "Referer": f"{origin}/",
            },
        )
        soup = self.make_soup(resp, "utf-8")
        results = []

        # Single match redirects directly to /book/<id>/
        if "/book/" in resp.url:
            h1 = soup.select_one("h1.booktitle, h1")
            if h1:
                author_el = soup.select_one(".booktag a.red")
                results.append(
                    SearchResult(
                        title=h1.get_text(strip=True),
                        url=resp.url,
                        info=f"Author: {author_el.get_text(strip=True)}" if author_el else "",
                    )
                )
            return results

        for item in soup.select(".bookbox, div.list-group-item, ul.list-group li"):
            a = item.select_one("h4 a, a[href*='/book/']")
            if not a or not a.get("href"):
                continue
            author_el = item.select_one(".author")
            results.append(
                SearchResult(
                    title=a.get_text(strip=True),
                    url=self.absolute_url(a["href"]),
                    info=author_el.get_text(strip=True) if author_el else "",
                )
            )
        return results

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url, encoding="utf-8")
        title_el = soup.select_one("h1.booktitle, h1")
        assert title_el, "No novel title"
        self.novel_title = title_el.get_text(strip=True)

        img = soup.select_one(".bookcover img")
        if img and img.get("src"):
            self.novel_cover = self.absolute_url(img["src"])

        author_el = soup.select_one(".booktag a.red")
        if author_el:
            self.novel_author = author_el.get_text(strip=True)

        intro_el = soup.select_one("p.bookintro")
        if intro_el:
            self.novel_synopsis = intro_el.get_text(strip=True)

        for a in soup.select("#list-chapterAll dd a, dl.book-list dd a"):
            href = a.get("href")
            if not href or "/book/" not in href:
                continue
            chap_id = len(self.chapters) + 1
            vol_id = 1 + (chap_id - 1) // 100
            if (chap_id - 1) % 100 == 0:
                self.volumes.append(Volume(id=vol_id))
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    volume=vol_id,
                    title=a.get_text(strip=True),
                    url=self.absolute_url(href),
                )
            )

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter.url, encoding="utf-8")
        body = soup.select_one(".readcotent, #contentbox")
        if not body:
            return ""
        for bad in body.select("script, style, iframe, .ad"):
            bad.decompose()
        return self.cleaner.extract_contents(body)
