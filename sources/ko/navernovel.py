# -*- coding: utf-8 -*-
import logging
import re
from urllib.parse import quote_plus

from lncrawl.core import Chapter, LegacyCrawler, SearchResult, Volume

logger = logging.getLogger(__name__)


class NaverWebNovelCrawler(LegacyCrawler):
    base_url = ["https://novel.naver.com/"]
    has_manga = False
    has_mtl = True
    request_rate_limit = 2

    def initialize(self):
        self.parser = "html.parser"

    def search_novel(self, query):
        encoded = quote_plus(query.strip())
        results = []
        seen = set()
        for section in ("best", "challenge"):
            try:
                soup = self.get_soup(
                    f"https://novel.naver.com/search?keyword={encoded}&section={section}"
                )
            except Exception as e:
                logger.warning("naver search (%s) failed: %s", section, e)
                continue
            for a in soup.select('a[href*="novelId="]'):
                href = a.get("href", "")
                m = re.search(r"novelId=(\d+)", href)
                if not m:
                    continue
                nid = m.group(1)
                if nid in seen:
                    continue
                title_el = a.select_one(".title, strong, span.tit") or a
                title = title_el.get_text(strip=True)
                if not title:
                    continue
                seen.add(nid)
                url = f"https://novel.naver.com/{section}/list?novelId={nid}"
                results.append(
                    SearchResult(
                        title=title,
                        url=url,
                        info=f"Section: {section}",
                    )
                )
        return results

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url)
        title_el = soup.select_one("h2.book_title, .section_area_info h2, h2")
        assert title_el, "No novel title"
        self.novel_title = title_el.get_text(strip=True)

        author_el = soup.select_one("span.author a, .info_group .author")
        if author_el:
            self.novel_author = author_el.get_text(strip=True)

        cover_el = soup.select_one("div.pic img, a.book_cover img")
        if cover_el and cover_el.get("src"):
            self.novel_cover = self.absolute_url(cover_el["src"])

        synopsis_el = soup.select_one("p.dsc")
        if synopsis_el:
            self.novel_synopsis = synopsis_el.get_text(strip=True)

        self.volumes.append(Volume(id=1))
        seen = set()
        for a in soup.select('ul.list_type2 li a[href*="volumeNo="], a[href*="detail?novelId="]'):
            href = a.get("href", "")
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)
            title_el = a.select_one("span.subj, .tit") or a
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    volume=1,
                    title=title_el.get_text(strip=True) or f"Episode {len(self.chapters) + 1}",
                    url=url,
                )
            )
        self.chapters.reverse()
        for i, ch in enumerate(self.chapters, start=1):
            ch.id = i

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter.url)
        body = soup.select_one("div.detail_view_content")
        if not body:
            return ""
        return self.cleaner.extract_contents(body)
