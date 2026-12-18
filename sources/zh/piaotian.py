# -*- coding: utf-8 -*-
import logging
import urllib.parse

from lncrawl.core import Chapter, LegacyCrawler, Volume

logger = logging.getLogger(__name__)

novel_search_url = "%s/modules/article/search.php"
cover_image_url = "%s/files/article/image/%s/%s/%ss.jpg"


class PiaoTian(LegacyCrawler):
    base_url = [
        "https://www.piaotia.com/",
        "https://www.ptwxz.com/",
    ]

    def search_novel(self, query):
        origin = "https://www.piaotia.com"
        encoded_query = urllib.parse.quote(query.encode("gb18030", errors="ignore"))
        search = urllib.parse.quote(" 搜 索 ".encode("gbk"))
        data = f"searchtype=articlename&searchkey={encoded_query}&Submit={search}"
        req_headers = {
            "Cache-Control": "no-cache",
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": origin,
            "Referer": novel_search_url % origin,
        }

        response = self.post_response(
            novel_search_url % origin,
            headers=req_headers,
            data=data,
        )
        soup = self.make_soup(response, "gb18030")

        results = []

        # if there is only one result, the search page redirects to bookinfo page of that result
        if "/bookinfo/" in response.url:
            h1 = soup.select_one("div#content table table table h1")
            if h1:
                tds = soup.select("div#content table tr td[width]")
                author = tds[2].get_text().replace("\xa0", "").replace("作 者：", "").strip() if len(tds) > 2 else ""
                results.append(
                    {
                        "title": h1.get_text(strip=True),
                        "url": response.url,
                        "info": f"Author: {author}",
                    }
                )
        else:
            for row in soup.select("div#content table tr")[1:]:
                link = row.select_one("td a")
                if not link or not link.get("href"):
                    continue
                tds = row.select("td")
                author = tds[2].get_text(strip=True) if len(tds) > 2 else ""
                results.append(
                    {
                        "title": link.get_text(strip=True),
                        "url": self.absolute_url(link["href"]),
                        "info": f"Author: {author}",
                    }
                )
        return results

    def read_novel_info(self):
        # Transform bookinfo page into chapter list page
        # https://www.piaotia.com/bookinfo/8/8866.html -> https://www.piaotia.com/html/8/8866/
        if self.novel_url.startswith("%sbookinfo/" % self.scraper.origin):
            self.novel_url = self.novel_url.replace("/bookinfo/", "/html/").replace(".html", "/")

        if self.novel_url.endswith("index.html"):
            self.novel_url = self.novel_url.replace("/index.html", "/")

        soup = self.get_soup(self.novel_url, encoding="gbk")

        self.novel_title = soup.select_one("div.title").text.replace("最新章节", "").strip()
        logger.info("Novel title: %s", self.novel_title)

        author = soup.select_one("div.list")
        author.select_one("a").decompose()
        self.novel_author = author.text.replace("作者：", "").strip()
        logger.info("Novel author: %s", self.novel_author)

        ids = self.novel_url.replace("%shtml/" % self.scraper.origin, "").split("/")
        logger.debug(self.scraper.origin)
        self.novel_cover = cover_image_url % (self.scraper.origin, ids[0], ids[1], ids[1])
        logger.info("Novel cover: %s", self.novel_cover)

        for a in soup.select("div.centent ul li a"):
            chap_id = len(self.chapters) + 1
            vol_id = 1 + len(self.chapters) // 100
            if chap_id % 100 == 1:
                self.volumes.append(Volume(id=vol_id))
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    volume=vol_id,
                    title=a.text,
                    url=self.novel_url + a["href"],
                )
            )

    def download_chapter_body(self, chapter):
        headers = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9"}
        raw_html = self.get_response(chapter.url, headers=headers)
        raw_html.encoding = "gbk"
        raw_text = raw_html.text.replace(
            '<script language="javascript">GetFont();</script>', '<div id="content">'
        )
        self.last_url = chapter.url
        soup = self.make_soup(raw_text)

        body = soup.select_one("div#content")
        for elem in body.select("h1, script, div, table"):
            elem.decompose()

        text = self.cleaner.extract_contents(body)

        return text
