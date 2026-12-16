from unittest.mock import patch

import pytest

from lncrawl.core import Chapter, PageSoup
from sources.en.n.novelbuddy import NovelbuddyCrawler


def test_search_preserves_reported_count_separately_from_latest():
    crawler = NovelbuddyCrawler()
    item = {
        "name": "Slime", "url": "https://novelbuddy.me/slime", "status": "ongoing",
        "cover": "/slime.jpg", "alternative_names": ["Another title"],
        "authors": [{"name": "A"}], "stats": {"chapters_count": 140},
        "latest_chapters": [{"number": "132.5", "body": "not a preview"}],
    }
    try:
        with patch.object(crawler.scraper, "get_json", return_value={"data": {"items": [item]}}) as api:
            hit, = crawler.search("Slime")
            api.assert_called_once()
        assert hit.info == "ongoing"
        assert hit.metadata["chapters_count"] == 140
        assert hit.metadata["latest_chapters"] == [{"number": "132.5"}]
        assert hit.metadata["alternative_names"] == ["Another title"]
        assert hit.metadata["cover"] == "/slime.jpg"
        assert hit.metadata["authors"][0]["name"] == "A"
    finally:
        crawler.close()


@pytest.mark.parametrize("origin", NovelbuddyCrawler.base_url)
def test_chapter_excludes_reader_controls_and_preserves_story(origin):
    crawler = NovelbuddyCrawler()
    chapter = Chapter(id=2, url=f"{origin}book/chapter-2")
    page = PageSoup.create(
        "<article><header><button>A+</button></header>"
        '<div class="novel-tts-content"><p>Next, she opened the door.</p>'
        "<p>Previous chapters were only a dream.</p></div>"
        '<div><a href="/book/chapter-1">Previous</a>'
        '<a href="/book/chapter-3">Next</a></div></article>'
    )
    try:
        with patch.object(crawler.scraper, "get_soup", return_value=page):
            crawler.download_chapter(chapter)
        assert "Next, she opened the door." in chapter.body
        assert "Previous chapters were only a dream." in chapter.body
        assert 'href="/book/chapter-1"' not in chapter.body
        assert 'href="/book/chapter-3"' not in chapter.body
        assert "A+" not in chapter.body
    finally:
        crawler.close()
