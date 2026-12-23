from lncrawl.core import PageSoup
from lncrawl.core.cleaner import TextCleaner


def test_strip_reader_ads_keeps_prose_and_credits():
    page = PageSoup.create(
        "<article><p>Translator: Mira • Editor: Lin</p>"
        '<div data-ad-slot="chapter_mid"><a href="/offer">Sale!</a></div>'
        "<p>New novel chapters are published on <b>ＮｏｖｅｌＦｉｒｅ．ｎｅｔ</b></p>"
        "<p>Visit NovelBuddy.me for more chapters!</p><p>Advertisement</p>"
        "<p>He stepped forward (freewebnovel.com) as the wind rose.</p>"
        "<p>She read about the advertisement on NovelFull.com.</p>"
        "<p>Read more chapters at the library.</p>"
        "<p>“Visit me tomorrow,” she said.</p>"
        '<p><img src="/illustration.jpg"/></p></article>'
    )
    html = TextCleaner(strip_reader_ads=True).extract_contents(page.select_one("article"))
    assert "Sale!" not in html and "New novel chapters" not in html
    assert "NovelBuddy" not in html and "Advertisement" not in html
    assert (
        "freewebnovel" not in html and "He stepped forward" in html and "as the wind rose." in html
    )
    assert "Translator: Mira • Editor: Lin" in html
    assert "She read about the advertisement on NovelFull.com." in html
    assert "Read more chapters at the library." in html
    assert "“Visit me tomorrow,” she said." in html and "illustration.jpg" in html


def test_custom_css_and_unicode_controls_preserve_prose():
    cleaner = TextCleaner(strip_reader_ads=True)
    cleaner.bad_css.update({".unit-promo", "aside > p:first-child"})
    page = PageSoup.create(
        '<article><p class="normal unit-promo">Ad</p><aside><p>Ad</p></aside>'
        '<a href="https://patreon.com/offer">Ad</a>'
        "<p>Лі\u200bто\x85\u00a0&amp; 秋\U000e0001.</p>"
        "<p>Visit <b>NovelBuddy.me</b> for more chapters!</p>"
        "<p>Після <i>грози</i>.</p></article>"
    )
    html = cleaner.extract_contents(page.select_one("article"))
    assert html == "<p>Літо\u00a0& 秋.</p><p>Після <i>грози</i>.</p>"


def test_other_adapters_keep_their_existing_text_policy():
    page = PageSoup.create("<article><p>NovelFull.com</p></article>")
    assert TextCleaner().extract_contents(page.select_one("article")) == "<p>NovelFull.com</p>"
