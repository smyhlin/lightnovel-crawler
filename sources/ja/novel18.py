# -*- coding: utf-8 -*-
import logging
from urllib.parse import quote_plus

from lncrawl.core import Volume
from sources.ja.syosetu import SyosetuCrawler

logger = logging.getLogger(__name__)
NOVEL18_API_URL = "https://api.syosetu.com/novel18api/api/?out=json&lim=20&of=t-n-w-s-ga-gp&word=%s"


class Novel18SyosetuCrawler(SyosetuCrawler):
    has_mtl = True
    base_url = "https://novel18.syosetu.com/"
    request_rate_limit = 2

    def initialize(self):
        self.scraper.cookies.set("over18", "yes", domain=".syosetu.com")
        self.scraper.cookies.set("over18", "yes", domain="novel18.syosetu.com")

    def search_novel(self, query):
        data = self.get_json(NOVEL18_API_URL % quote_plus(query.strip()))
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
                    "url": f"https://novel18.syosetu.com/{ncode}/",
                    "info": " | ".join(parts),
                }
            )
        return results
