from unittest.mock import patch

import pytest

from lncrawl.core import Chapter, Novel, PageSoup
from sources.en.n.novelbuddy import NovelbuddyCrawler


def test_search_preserves_reported_count_separately_from_latest():
    crawler = NovelbuddyCrawler()
    item = {
        "name": "Slime",
        "url": "/titles/Ab12-slime",
        "status": "ongoing",
        "cover": "//rs.novelbuddy.me/covers/slime.webp",
        "alternative_names": ["Another title"],
        "alt_names": [{"name": "Third Title"}],
        "authors": [{"name": "A"}],
        "stats": {"chapters_count": 140},
        "genres": [{"id": "g87", "name": "Fantasy"}],
        "summary": "A short synopsis.",
        "latest_chapters": [{"number": "132.5", "body": "not a preview"}],
    }
    try:
        with patch.object(
            crawler.scraper, "get_json", return_value={"data": {"items": [item]}}
        ) as api:
            (hit,) = crawler.search("Slime")
            api.assert_called_once()
        assert hit.title == "Slime"
        assert hit.url == "https://novelbuddy.me/titles/Ab12-slime"
        assert hit.info == "ongoing"
        assert hit.metadata["chapters_count"] == 140
        assert hit.metadata["latest_chapters"] == [{"number": "132.5"}]
        assert hit.metadata["alternative_names"] == ["Another title"]
        assert hit.metadata["alt_names"] == [{"name": "Third Title"}]
        assert hit.metadata["cover"] == "https://rs.novelbuddy.me/covers/slime.webp"
        assert hit.metadata["authors"][0]["name"] == "A"
        assert hit.metadata["genres"] == ["Fantasy"]
        assert hit.metadata["summary"] == "A short synopsis."
    finally:
        crawler.close()


@pytest.mark.parametrize("path", ["titles/Ab12-slime", "slime"])
def test_reads_display_metadata_and_complete_toc(path):
    crawler = NovelbuddyCrawler()
    novel = Novel(url=f"https://novelbuddy.io/{path}")
    api = "https://api.novelbuddy.me/titles"
    prefix = "/titles/Ab12-slime"
    toc = [
        {"id": "C9", "name": "An Interlude", "number": 4.5, "url": f"{prefix}/C9-interlude"},
        {"id": "BG", "name": "Chapter 4", "number": 4, "url": f"{prefix}/BG-chapter-4"},
        {"id": "DQ", "name": "Prologue", "number": 0, "url": f"{prefix}/DQ-prologue"},
    ]
    replies = {
        f"{api}/Ab12": {
            "data": {
                "title": {
                    "name": "Slime",
                    "cover": "http://rs.novelbuddy.me/covers/slime.webp",
                    "authors": [{"id": "A12", "name": "A. Writer"}],
                    "genres": [{"id": "G12", "name": "Fantasy"}],
                    "status": "Completed",
                    "alt_names": [
                        {"name": "Another title", "language": "en"},
                        {"name": "第三標題"},
                    ],
                    "alt_name": "Another title",
                    "summary": "<p>A <b>short</b> synopsis.</p>",
                    "chapters": toc[:1],
                }
            }
        },
        f"{api}/Ab12/chapters": {"data": {"chapters": toc}},
    }
    if path == "slime":
        replies[f"{api}/by-slug/slime"] = {"data": {"new_url": prefix, "title_sqid": "Ab12"}}
    try:
        with patch.object(crawler.scraper, "get_json", side_effect=replies.__getitem__):
            crawler.read_novel(novel)
        assert novel.title == "Slime"
        assert novel.cover_url == "https://rs.novelbuddy.me/covers/slime.webp"
        assert novel.author == "A. Writer"
        assert novel.tags == ["Fantasy"]
        assert novel.status == "Completed"
        assert novel.alternative_names == ["Another title", "第三標題"]
        assert "synopsis." in novel.synopsis
        assert [(chapter.id, chapter.title, chapter.url) for chapter in novel.chapters] == [
            (1, "Prologue", f"https://novelbuddy.me{prefix}/DQ-prologue"),
            (2, "Chapter 4", f"https://novelbuddy.me{prefix}/BG-chapter-4"),
            (3, "An Interlude", f"https://novelbuddy.me{prefix}/C9-interlude"),
        ]
    finally:
        crawler.close()


@pytest.mark.parametrize("origin", NovelbuddyCrawler.base_url)
def test_chapter_excludes_reader_controls_and_preserves_story(origin):
    crawler = NovelbuddyCrawler()
    url = f"{origin}titles/Ab12-book/Bc23-chapter-2"
    chapter = Chapter(id=2, url=url.replace("https:", "http:", 1))
    page = PageSoup.create(
        "<article><header><button>A+</button></header>"
        "<div><label>Translate to</label></div>"
        '<div class="novel-tts-content"><div><p>Next, she opened the door.</p></div>'
        '<div class="my-4"><ins>Advertisement</ins></div>'
        "<div><p>Previous chapters were only a dream.</p></div></div>"
        '<div><a href="/book/chapter-1">Previous chapter</a>'
        '<a href="/book/chapter-3">Next chapter</a></div></article>'
    )
    try:
        with patch.object(crawler.scraper, "get_soup", return_value=page) as request:
            crawler.download_chapter(chapter)
        request.assert_called_once_with(url)
        assert chapter.body.index("Next, she opened the door.") < chapter.body.index(
            "Previous chapters were only a dream."
        )
        for reader_text in (
            "A+",
            "Translate to",
            "Advertisement",
            "Previous chapter<",
            "Next chapter<",
        ):
            assert reader_text not in chapter.body
    finally:
        crawler.close()
