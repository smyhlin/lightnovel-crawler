from contextlib import closing
import time
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlencode, urlparse

from ..core import Novel, PageSoup, SoupTemplate, Volume
from ..exceptions import LNException


class NovelMTLTemplate(SoupTemplate):
    is_template = True

    search_item_list_selector = "ul.novel-list .novel-item a"
    search_item_title_selector = ".novel-title"
    search_item_info_selector = ".novel-stats"

    novel_title_selector = ".novel-info .novel-title"
    novel_cover_selector = "#novel figure.cover img"
    novel_author_selector = '.novel-info .author span[itemprop="author"]'
    novel_tags_selector = ".categories a"
    novel_synopsis_selector = ".summary .content"

    pagination_selector = "#chapters .pagination a[href]"
    chapter_list_selector = "ul.chapter-list li a"
    chapter_title_selector = ".chapter-title"
    chapter_body_selector = ".chapter-content"
    request_rate_limit = 1.4

    def initialize(self) -> None:
        self.cur_time = int(1000 * time.time())

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}search.html")
        form = soup.select_one('.search-container form[method="post"]')
        if not form:
            raise LNException("No search form")
        action_url = self.absolute_url(form["action"])
        payload = {input["name"]: input["value"] for input in form.select("input")}
        payload["keyboard"] = query
        response = self.scraper.submit_form(action_url, payload)
        soup = self.scraper.make_soup(response)
        return soup.select(self.search_item_list_selector)

    def parse_search_item_info(self, soup: PageSoup) -> str:
        info_tags = soup.select(self.search_item_info_selector)
        return " | ".join([x.text.strip() for x in info_tags])

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        landing_links = tag.select(self.chapter_list_selector)
        seen_urls: Set[str] = set()
        landing_urls: List[str] = []
        for link in landing_links:
            href = link.get_attr("href")
            chapter_url = self.absolute_url(href, page_url=novel.url) if href else ""
            if chapter_url and chapter_url not in seen_urls:
                seen_urls.add(chapter_url)
                landing_urls.append(chapter_url)
                yield link

        paginations = tag.select(self.pagination_selector)
        if not paginations:
            return

        parsed_links: List[Tuple[int, str, str, Dict[str, List[str]]]] = []
        for anchor in paginations:
            href = anchor.get_attr("href")
            if not href:
                continue
            qparams = parse_qs(urlparse(href).query, keep_blank_values=True)
            values = qparams.get("page")
            if values is None:
                continue
            if len(values) != 1 or not values[0].isascii() or not values[0].isdecimal():
                raise LNException("Invalid chapter list page number")
            num = int(values[0])
            abs_url = self.absolute_url(href, page_url=novel.url)
            parsed_links.append((num, anchor.text.strip(), abs_url.split("?")[0], qparams))

        if not parsed_links:
            return

        page_count, _, common_page_url, base_params = max(parsed_links, key=lambda item: item[0])
        page_numbers = {num for num, _, _, _ in parsed_links}
        active_tag = tag.select_one(
            "#chapters .pagination .active, #chapters .pagination li.active"
        )
        active_text = active_tag.text.strip() if active_tag else ""
        is_explicit_zero_based = (0 in page_numbers) or any(
            num == 1 and text == "2" for num, text, _, _ in parsed_links
        )
        landing_is_page_one = (
            bool(landing_urls)
            and not is_explicit_zero_based
            and (
                active_text == "1"
                or any(num == 1 and text == "1" for num, text, _, _ in parsed_links)
                or (min(page_numbers) == 2)
            )
        )

        if not landing_urls:
            start_page = 0 if 0 in page_numbers else 1
        elif landing_is_page_one:
            start_page = 2
        else:
            start_page = 1

        if start_page > page_count:
            return

        def page_url_for(page_no: int) -> str:
            page_params = dict(base_params)
            page_params["page"] = [str(page_no)]
            return f"{common_page_url}?{urlencode(page_params, doseq=True)}"

        pages_to_fetch = list(range(start_page, page_count + 1))
        fetched = self.taskman.resolve_ordered_bounded(
            pages_to_fetch,
            lambda p: self.taskman.submit_task(self.scraper.get_soup, page_url_for(p)),
            desc="TOC",
            unit="page",
        )
        with closing(fetched):
            for page_no, page in fetched:
                if page is None:
                    raise LNException(f"Missing chapter list page {page_no}")
                links = page.select(self.chapter_list_selector)
                if not links:
                    raise LNException(f"Chapter list page {page_no} is empty")
                url_for_page = page_url_for(page_no)
                page_urls: List[str] = []
                for link in links:
                    href = link.get_attr("href")
                    chapter_url = self.absolute_url(href, page_url=url_for_page) if href else ""
                    if not chapter_url:
                        raise LNException(f"Invalid chapter URL on page {page_no}")
                    page_urls.append(chapter_url)

                # When landing vs page=1 base index is ambiguous and page=1 mirrors the
                # landing rows verbatim, consume the landing list once instead of duplicating it.
                if (
                    page_no == 1
                    and landing_urls
                    and not is_explicit_zero_based
                    and page_urls == landing_urls
                ):
                    continue

                if len(set(page_urls)) != len(page_urls) or any(u in seen_urls for u in page_urls):
                    raise LNException(f"Chapter list page {page_no} repeated chapters")
                seen_urls.update(page_urls)
                yield from links
