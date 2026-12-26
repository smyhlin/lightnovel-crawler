import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, TypeVar, Union
import unicodedata
from urllib.parse import urlsplit

from bs4 import Comment, Tag
from bs4.element import NavigableString
from scraper import PageSoup

T = TypeVar("T")

_SIMPLE_CLASS = re.compile(r"\.[a-zA-Z_][a-zA-Z0-9_-]*")


def _bad_selector(selectors: Set[str]) -> str:
    # Most paragraphs have no class. Check that once, not once per ad class.
    # Leave site-specific combinators and other CSS to SoupSieve unchanged.
    classes = []
    other = []
    for selector in selectors:
        (classes if _SIMPLE_CLASS.fullmatch(selector) else other).append(selector)
    if classes:
        other.append("[class]:is(" + ",".join(classes) + ")")
    return ",".join(other)


# A site name in prose, a translator credit, or a generic link is not an ad.
# Match whole promotional lines; only explicit parenthesized site watermarks
# can be stripped from the middle of a paragraph.
_READER_SITE = (
    r"(?:freewebnovel|novelfull|readnovelfull|novelfire|novelbuddy|novelping|"
    r"novelbin|novelnext|novelusb|boxnovel|lightnovelworld|lightnovelpub|lightnovelheaven|ranobes|"
    r"pandanovel|novelupdates|wuxiaworld|webnovelpub|bednovel)"
)
_READER_HOST = _READER_SITE + r"(?:com|net|org|me|io|co|cc|info|site|top)"
_PROMO_LINE = re.compile(
    r"(?:advertisement|advertisements|adbreak|"
    rf"(?:https?)?(?:www)?{_READER_HOST}|"
    r"(?:(?:please)?(?:visit|search|read(?:the)?(?:latest|more|new)?chapters?(?:at|on))|"
    r"newnovelchaptersarepublishedon|thischapterisupdatedby|updates?by|"
    r"thesourceofthiscontentis|updatedfirston|followcurrentnovelson)"
    rf"(?:https?)?(?:www)?(?:{_READER_HOST}|{_READER_SITE})"
    r"(?:ongoogle|formorechapters|toreadmorechapters|forthelatestchapters)?)"
)
_INLINE_SITE = re.compile(
    rf"\((?:https?://)?(?:www\.)?{_READER_SITE}\.(?:com|net|org|me|io|cc|top)/?\)", re.I
)


def _clean_reader_line(tag: Tag) -> None:
    if len(tag.contents) == 1 and type(tag.contents[0]) is NavigableString:
        text = tag.contents[0].strip()
    else:
        if tag.find("img"):
            return
        text = tag.get_text(strip=True)
    if 0 < len(text) <= 180:
        key = unicodedata.normalize("NFKC", text).casefold()
        key = "".join(ch for ch in key if ch.isalnum())
        if _PROMO_LINE.fullmatch(key):
            tag.extract()
            return
    if "(" in text and "." in text:
        for string in tag.find_all(string=_INLINE_SITE):
            string.replace_with(_INLINE_SITE.sub("", string))


class TextCleaner:
    def __init__(self, *, strip_reader_ads: bool = False) -> None:
        self.strip_reader_ads = strip_reader_ads
        self.line_separator = "<br>"
        self.bad_text_replacement = "\u2423"

        self.bad_text_regex: Set[Union[str, re.Pattern[str]]] = set(
            [
                # remove entire paragraph containing a string or regex pattern
                # WARNING: dangerous to use. use bad_tag_text_pairs instead
            ]
        )
        self.bad_tag_text_pairs: Dict[str, Union[str, re.Pattern[str], List[Any]]] = {
            # a { tag-name: string or regex pattern } to remove.
            # the tag will be removed if the text inside contains the pattern
        }

        self.bad_tags: Set[str] = {
            # tag names to remove
            "address",
            "amp-auto-ads",
            "audio",
            "button",
            "figcaption",
            "footer",
            "form",
            "header",
            "iframe",
            "input",
            "ins",
            "map",
            "nav",
            "noscript",
            "object",
            "output",
            "pirate",
            "script",
            "select",
            "source",
            "style",
            "textarea",
            "tfoot",
            "video",
        }
        self.bad_css: Set[str] = {
            # css selector to select and remove tags
            ".adblock-service",
            ".sharedaddy",
            ".saboxplugin-wrap",
            ".adbox",
            ".ads-middle",
            ".ads",
            ".adsbygoogle",
            ".adsense-code",
            ".cb_p6_patreon_button",
            ".code-block",
            ".ezoic-ad-adaptive",
            ".ezoic-ad",
            ".ezoic-adpicker-ad",
            ".googlepublisherads",
            ".inline-ad-slot",
            ".jp-relatedposts",
            ".sharedaddy",
            ".wp-post-navigation",
            "a[href*='patreon.com']",
            "a[href*='paypal.me']",
        }
        if strip_reader_ads:
            self.bad_css.update(
                {
                    "[data-ad-slot]",
                    "[data-ad-client]",
                    ".ad-container",
                    ".advertisement",
                    ".ad-wrapper",
                    ".ad-banner",
                    ".chapter-ads",
                }
            )
        self.p_block_tags: Set[str] = {
            # tags that can be used as paragraph break
            "article",
            "aside",
            "div",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "main",
            "p",
            "section",
        }
        self.unchanged_tags: Set[str] = {
            # tags to keep unchanged with text and attributes
            "canvas",
            "img",
            "pre",
        }
        self.plain_text_tags: Set[str] = {
            # tags that will be joined together in a paragraph
            "a",
            "abbr",
            "acronym",
            "label",
            "span",
            "time",
        }
        self.substitutions: Dict[str, str] = {
            # replace one string with another one
            # "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            r"\u003c": "&lt;",
            r"\u003e": "&gt;",
            # '"s': "'s",
            # "“s": "'s",
            # "”s": "'s",
        }
        self.whitelist_attributes: Set[str] = {
            # the attributes to keep while cleaning a tag
            "src",
            "style",
            # table and table children attributes
            "colspan",
            "rowspan",
            "headers",
            "scope",
            "axis",
            "id",  # id required for headers ref
        }
        self.whitelist_css_property: Set[str] = {
            # the css styles to keep while cleaning style tag
            "font-style",
            "font-weight",
        }
        self.image_src_attributes: Union[List[str], Sequence[str], Set[str]] = [
            "data-lazy-src",
            "data-src",
            "src",
        ]

    def extract_contents(self, tag: Union[Tag, PageSoup, None]) -> str:
        if isinstance(tag, PageSoup):
            tag = tag.tag
        if not isinstance(tag, Tag):
            return ""
        self.clean_contents(tag)
        body = self.extract_paragraphs(tag)
        paragraphs = " ".join(body).split(self.line_separator)
        combined = "".join([f"<p>{p.strip()}</p>" for p in paragraphs if p.strip()])
        return self.remove_bad_texts(combined)

    def clean_contents(self, div: T) -> T:
        if isinstance(div, PageSoup):
            tag = self.clean_contents(div.tag)
            return PageSoup(tag)  # type: ignore[return-value]

        if not isinstance(div, Tag):
            return div

        if self.bad_css:
            for bad in div.select(_bad_selector(self.bad_css)):
                bad.extract()

        if self.bad_tag_text_pairs:
            for tag in div.select(",".join(self.bad_tag_text_pairs.keys())):
                if self.tag_contains_bad_text(tag):
                    tag.extract()

        for tag in div.find_all(True):
            if isinstance(tag, Comment):
                tag.extract()  # Remove comments
                continue
            if not isinstance(tag, Tag):
                continue  # Skip elements that are not a Tag
            if tag.name in self.bad_tags:
                tag.extract()  # Remove bad tags
            elif tag.name in ["br", "hr"]:
                self.extract_on_duplicate_sibling(tag)
            elif tag.name == "img":
                self.clean_image(tag)
            else:
                if self.strip_reader_ads and tag.name == "p":
                    _clean_reader_line(tag)
                self.clean_attributes(tag)

        self.clean_attributes(div)
        return div  # type:ignore

    def clean_text(self, text) -> str:
        text = str(text).strip()
        # Avoid building a translation table over every Unicode code point at import.
        # Keep separators (including NBSP); only format and control codes are removed.
        if not text.isprintable():
            text = "".join(ch for ch in text if unicodedata.category(ch) not in {"Cf", "Cc"})
        if not hasattr(self, "_subs_"):
            self._subs_ = re.compile(
                "|".join([f"({x})" for x in self.substitutions.keys()]),
                flags=re.IGNORECASE,
            )
        text = self._subs_.sub(lambda m: self.substitutions[str(m.group(0)).lower()], text)
        return text

    def extract_on_duplicate_sibling(self, tag: Tag):
        next_tag = tag.next_sibling
        if not isinstance(next_tag, Tag):
            return
        if next_tag.name == tag.name:
            tag.extract()

    def clean_attributes(self, tag: Tag):
        if not tag.attrs:
            return
        attrs = {}
        for name, value in tag.attrs.items():
            if name not in self.whitelist_attributes:
                continue
            if name == "style":
                value = self.clean_style_value(str(value))
            if value:
                attrs[name] = value
        tag.attrs = attrs

    def tag_contains_bad_text(self, tag: Tag) -> bool:
        pattern = self.bad_tag_text_pairs.get(tag.name)
        if not pattern:
            return False
        text = tag.text
        if not text or not text.strip():
            if tag.find(self.unchanged_tags):
                return False
            return True
        if isinstance(pattern, list):
            pattern = "|".join([f"({x})" for x in pattern if x])
        if not isinstance(pattern, re.Pattern):
            pattern = re.compile(pattern, re.M)
            self.bad_tag_text_pairs[tag.name] = pattern
        return bool(pattern.search(text))

    @staticmethod
    def _ordered_image_src_attributes(attrs: Iterable[str]) -> List[str]:
        if isinstance(attrs, (list, tuple)):
            return list(attrs)
        preferred = ("data-lazy-src", "data-src")
        attr_set = set(attrs)
        ordered = [name for name in preferred if name in attr_set]
        ordered.extend(sorted(name for name in attr_set if name not in preferred and name != "src"))
        if "src" in attr_set:
            ordered.append("src")
        return ordered

    @staticmethod
    def valid_image_src(value: Any) -> Optional[str]:
        """Check the raw candidate before resolving it against a page URL."""
        if isinstance(value, list):
            value = " ".join(str(item) for item in value if item)
        if not isinstance(value, str):
            return None
        src = value.strip()
        if not src or src.startswith("#"):
            return None
        try:
            parsed = urlsplit(src)
        except ValueError:
            return None
        if parsed.scheme and parsed.scheme not in ("http", "https"):
            return None
        if (parsed.scheme or src.startswith("//")) and not parsed.hostname:
            return None
        return src

    def clean_image(self, tag: Tag):
        src = None
        for name in self._ordered_image_src_attributes(self.image_src_attributes):
            src = self.valid_image_src(tag.get(name))
            if src:
                break
        if not src:
            tag.extract()
        else:
            tag.attrs = {"src": src}

    def clean_style_value(self, style: str) -> str:
        clean_css = []
        css = {
            item[0].strip().lower(): item[1].strip()
            for item in [x.split(":", 1) for x in style.split(";")]
            if len(item) == 2 and item[0].strip()
        }
        for name in self.whitelist_css_property:
            value = css.get(name)
            if value:
                clean_css.append(f"{name}:{value}")
        return ";".join(clean_css)

    def extract_paragraphs(self, tag) -> list:
        if not isinstance(tag, Tag):
            return []

        body = []
        for elem in tag.contents:
            if isinstance(elem, Comment):
                continue
            if not isinstance(elem, Tag):
                body.append(self.clean_text(elem))
                continue
            if elem.name in self.unchanged_tags:
                body.append(str(elem))
                continue
            if elem.name == "hr":
                body.append(self.line_separator)
                # body.append('-' * 8)
                # body.append(LINE_SEP)
                continue
            if elem.name == "br":
                body.append(self.line_separator)
                continue
            # if not elem.text.strip():
            #     continue

            is_block = elem.name in self.p_block_tags
            is_plain = elem.name in self.plain_text_tags
            if len(elem.contents) == 1 and type(elem.contents[0]) is NavigableString:
                content = self.clean_text(elem.contents[0])
            else:
                content = " ".join(self.extract_paragraphs(elem))

            if is_block:
                body.append(self.line_separator)

            for line in content.split(self.line_separator):
                line = line.strip()
                if not line:
                    continue
                if not (is_plain or is_block):
                    line = "<%s>%s</%s>" % (elem.name, line, elem.name)
                body.append(line)
                body.append(self.line_separator)

            if body and body[-1] == self.line_separator and not is_block:
                body.pop()

        parts = []
        for part in body:
            part = part.strip()
            if not part:
                continue
            if (
                self.strip_reader_ads
                and parts
                and parts[-1].endswith(">")
                and parts[-1] != self.line_separator
                and part[0] in ".,!?;:"
            ):
                parts[-1] += part
            else:
                parts.append(part)
        return parts

    def remove_bad_texts(self, text: str) -> str:
        text = str(text or "").strip()
        if not (text and self.bad_text_regex):
            return text
        if not hasattr(self, "__blacklist__"):
            pattern = re.compile("|".join([f"({r})" for r in self.bad_text_regex]))
            self.__blacklist__ = pattern
        return self.__blacklist__.sub(self.bad_text_replacement, text)
