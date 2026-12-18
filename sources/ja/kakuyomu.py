# -*- coding: utf-8 -*-
import json
import logging
import re
from urllib.parse import quote_plus

from lncrawl.core import Chapter, LegacyCrawler, SearchResult, Volume

logger = logging.getLogger(__name__)


def _extract_next_data(soup):
    script = soup.select_one("script#__NEXT_DATA__")
    if not script or not script.string:
        return None
    try:
        return json.loads(script.string)
    except Exception:
        return None


class KakuyomuCrawler(LegacyCrawler):
    base_url = ["https://kakuyomu.jp/"]
    has_manga = False
    has_mtl = True
    request_rate_limit = 2

    def initialize(self):
        self.parser = "html.parser"

    def search_novel(self, query):
        soup = self.get_soup(f"https://kakuyomu.jp/search?q={quote_plus(query.strip())}")
        results = []
        nd = _extract_next_data(soup)
        apollo = (
            (nd or {}).get("props", {}).get("pageProps", {}).get("__APOLLO_STATE__", {})
        )
        seen = set()
        if isinstance(apollo, dict):
            for key, obj in apollo.items():
                if not key.startswith("Work:") or not isinstance(obj, dict):
                    continue
                wid = obj.get("id")
                title = (obj.get("title") or "").strip()
                if not wid or not title or wid in seen:
                    continue
                seen.add(wid)
                ep_count = obj.get("publicEpisodeCount")
                pts = obj.get("totalReviewPoint")
                parts = []
                if ep_count:
                    parts.append(f"Ep: {ep_count}")
                if pts:
                    parts.append(f"Pts: {pts:,}")
                results.append(
                    SearchResult(
                        title=title,
                        url=f"https://kakuyomu.jp/works/{wid}",
                        info=" | ".join(parts),
                    )
                )
        if not results:
            for a in soup.select('a[href^="/works/"]'):
                href = a.get("href", "")
                m = re.match(r"^/works/(\d+)$", href)
                if not m or m.group(1) in seen:
                    continue
                title = a.get_text(strip=True)
                if not title:
                    continue
                seen.add(m.group(1))
                results.append(
                    SearchResult(
                        title=title,
                        url=f"https://kakuyomu.jp{href}",
                    )
                )
        return results

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url)
        nd = _extract_next_data(soup)
        apollo = (
            (nd or {}).get("props", {}).get("pageProps", {}).get("__APOLLO_STATE__", {})
        )
        m_id = re.search(r"/works/(\d+)", self.novel_url)
        work_id = m_id.group(1) if m_id else ""
        work_obj = apollo.get(f"Work:{work_id}", {}) if isinstance(apollo, dict) else {}

        self.novel_title = (work_obj.get("title") or "").strip()
        if not self.novel_title:
            h1 = soup.select_one("h1")
            assert h1, "No novel title"
            self.novel_title = h1.get_text(strip=True)

        author_ref = (work_obj.get("author") or {}).get("__ref") if isinstance(work_obj.get("author"), dict) else None
        if author_ref and isinstance(apollo.get(author_ref), dict):
            author_obj = apollo[author_ref]
            self.novel_author = (author_obj.get("activityName") or author_obj.get("name") or "").strip()

        self.novel_synopsis = (work_obj.get("introduction") or "").strip()

        # Prefer tableOfContentsV2 from __APOLLO_STATE__
        added = set()
        toc_refs = work_obj.get("tableOfContentsV2") or work_obj.get("tableOfContents") or []
        if isinstance(apollo, dict) and toc_refs:
            for toc_ref in toc_refs:
                ref_key = toc_ref.get("__ref") if isinstance(toc_ref, dict) else None
                toc_obj = apollo.get(ref_key) if ref_key else None
                if not isinstance(toc_obj, dict):
                    continue
                chap_ref = (toc_obj.get("chapter") or {}).get("__ref") if isinstance(toc_obj.get("chapter"), dict) else None
                if chap_ref and isinstance(apollo.get(chap_ref), dict):
                    vol_title = (apollo[chap_ref].get("title") or "").strip()
                    self.volumes.append(Volume(id=len(self.volumes) + 1, title=vol_title))
                elif not self.volumes:
                    self.volumes.append(Volume(id=1))
                vol_id = len(self.volumes)
                for ep_ref in toc_obj.get("episodeUnions") or []:
                    ek = ep_ref.get("__ref") if isinstance(ep_ref, dict) else None
                    ep = apollo.get(ek) if ek else None
                    if not isinstance(ep, dict) or not ep.get("id"):
                        continue
                    eid = str(ep["id"])
                    if eid in added:
                        continue
                    added.add(eid)
                    self.chapters.append(
                        Chapter(
                            id=len(self.chapters) + 1,
                            volume=vol_id,
                            title=(ep.get("title") or f"Episode {len(self.chapters) + 1}").strip(),
                            url=f"https://kakuyomu.jp/works/{work_id}/episodes/{eid}",
                        )
                    )

        if not self.chapters:
            self.volumes.append(Volume(id=1))
            for a in soup.select(f'a[href*="/works/{work_id}/episodes/"]'):
                href = a.get("href", "")
                if href in added:
                    continue
                added.add(href)
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        volume=1,
                        title=a.get_text(strip=True),
                        url=self.absolute_url(href),
                    )
                )

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter.url)
        body = soup.select_one(".widget-episodeBody")
        if not body:
            return ""
        return self.cleaner.extract_contents(body)
