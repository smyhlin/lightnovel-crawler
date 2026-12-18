# -*- coding: utf-8 -*-
from concurrent.futures import ThreadPoolExecutor
import logging
from urllib.parse import quote_plus

from bs4 import element

from lncrawl.core import Chapter, LegacyCrawler, Volume

logger = logging.getLogger(__name__)
NOVEL_API_URL = "https://api.syosetu.com/novelapi/api/?out=json&lim=20&of=t-n-w-s-ga-gp&word=%s"


class SyosetuCrawler(LegacyCrawler):
    has_mtl = True
    base_url = "https://ncode.syosetu.com/"
    request_rate_limit = 2

    def search_novel(self, query):
        data = self.get_json(NOVEL_API_URL % quote_plus(query.strip()))
        if not isinstance(data, list) or len(data) <= 1:
            return []
        results = []
        for item in data[1:]:
            if not isinstance(item, dict) or not item.get("ncode"):
                continue
            ncode = str(item["ncode"]).lower()
            title = str(item.get("title") or ncode).strip()
            writer = str(item.get("writer") or "").strip()
            ch_count = item.get("general_all_no") or 0
            points = item.get("global_point") or 0
            parts = []
            if writer:
                parts.append(f"Author: {writer}")
            if ch_count:
                parts.append(f"Ch: {ch_count}")
            if points:
                parts.append(f"Pts: {points:,}")
            results.append(
                {
                    "title": title,
                    "url": f"https://ncode.syosetu.com/{ncode}/",
                    "info": " | ".join(parts),
                }
            )
        return results

    def read_novel_info(self):
        base = self.novel_url.rstrip("/")
        soup = self.get_soup(f"{base}/")

        title_el = soup.select_one(".p-novel__title, .novel_title, h1")
        assert title_el, "No novel title"
        self.novel_title = title_el.get_text(strip=True)
        logger.debug("Novel title: %s", self.novel_title)

        author_tag = soup.select_one(".p-novel__author a, .novel_writername a, .p-novel__author")
        if author_tag:
            self.novel_author = author_tag.get_text(strip=True).replace("作者：", "").strip()

        synopsis_tag = soup.select_one(".p-novel__summary, #novel_ex")
        if synopsis_tag:
            self.novel_synopsis = synopsis_tag.get_text("\n", strip=True)

        soups = []
        pager_last = soup.select_one(".c-pager__item--last")
        if pager_last and pager_last.get("href"):
            try:
                page_num = int(pager_last["href"].split("=")[-1])
            except ValueError:
                page_num = 1
            with ThreadPoolExecutor() as executor:
                futures = [
                    executor.submit(self.get_soup, f"{base}/?p={x}")
                    for x in range(1, page_num + 1)
                ]
                for future in futures:
                    soups.append(future.result())
        else:
            soups.append(soup)

        volume_id = 0
        chapter_id = 0
        self.volumes.append(Volume(id=0))
        for page_soup in soups:
            eplist = page_soup.select_one(".p-eplist, .index_box")
            if not eplist:
                continue
            for tag in eplist:
                if type(tag) is element.NavigableString:
                    continue
                classes = tag.attrs.get("class", [])
                if "p-eplist__chapter-title" in classes or "chapter_title" in classes:
                    volume_id += 1
                    self.volumes.append(
                        Volume(
                            id=volume_id,
                            title=tag.get_text(strip=True),
                        )
                    )
                else:
                    links = tag.select("a[href]")
                    if not links:
                        continue
                    a = links[0]
                    chapter_id += 1
                    self.chapters.append(
                        Chapter(
                            id=chapter_id,
                            volume=volume_id,
                            title=a.get_text(strip=True),
                            url=self.absolute_url(a["href"]),
                        )
                    )

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter["url"])
        contents = soup.select_one(".p-novel__body, #novel_honbun")
        if not contents:
            return ""
        return self.cleaner.extract_contents(contents)
