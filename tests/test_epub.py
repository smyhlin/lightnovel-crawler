from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch
from xml.etree import ElementTree
from zipfile import ZIP_STORED, ZipFile

from lncrawl.dao import Artifact, OutputFormat
from lncrawl.exceptions import AbortedException
from lncrawl.services.binder import epub as binder
from lncrawl.services.file import FileService

NS = {
    "x": "http://www.w3.org/1999/xhtml",
    "epub": "http://www.idpf.org/2007/ops",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
}


class _FixtureFiles(FileService):
    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root


class EpubTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        self.work = root / "work"
        self.work.mkdir()
        self.files = _FixtureFiles(root / "data")
        self.artifact = Artifact(novel_id="book", file_name="book.epub", format=OutputFormat.epub)
        self.output = self.files.resolve(self.artifact.output_file)
        self.novel = SimpleNamespace(
            id="book",
            url="https://example.com/book",
            title="A & B",
            authors="Book Author",
            synopsis="First line\nSecond line",
            language="en",
            rtl=True,
            tags=["Fantasy"],
            extra={"alternative_names": ["Other title"]},
            created_at=0,
            updated_at=3000,
            cover_file="cover.jpg",
            cover_available=True,
        )
        self.volumes = [
            SimpleNamespace(id="v1", serial=1, title="Volume One"),
            SimpleNamespace(id="v2", serial=2, title="No local chapters"),
        ]
        self.chapters = {
            "v1": [
                SimpleNamespace(
                    serial=serial,
                    title=title,
                    content_file=f"original-{serial}.zst",
                    is_available=True,
                )
                for serial, title in ((1, "Chapitre I"), (2, "Chapter II"), (3, "Chapitre III"))
            ],
            "v2": [SimpleNamespace(serial=4, is_available=False)],
        }
        self.translations = {
            serial: SimpleNamespace(content_file=f"target-{serial}.zst", is_available=True)
            for serial in (1, 3, 4)
        }
        self.images = [
            SimpleNamespace(id="illustration", image_file="illustration.jpg", is_available=True),
            SimpleNamespace(id="missing", is_available=False),
        ]
        self.context = SimpleNamespace(
            novels=SimpleNamespace(get=lambda novel_id, language: self.novel),
            volumes=SimpleNamespace(list=lambda novel_id, language: self.volumes),
            chapters=SimpleNamespace(
                list=lambda volume_id, language: self.chapters[volume_id],
                get_chapter_translation=lambda chapter, language: self.translations.get(
                    chapter.serial
                ),
            ),
            images=SimpleNamespace(list=lambda novel_id: self.images),
            files=self.files,
        )

    def test_translated_epub_preserves_package_navigation_and_placeholders(self) -> None:
        self.artifact.language = "fr"
        self.files.save("cover.jpg", b"cover bytes")
        self.files.save("illustration.jpg", b"illustration bytes")
        for serial in (1, 2, 3):
            self.files.save_text(f"original-{serial}.zst", f"Original {serial}")
        self.files.save_text(
            "target-1.zst",
            '<p>Traduit &amp; <em>mis en forme</em><img src="images/illustration.jpg">'
            '<span epub:type="pagebreak" id="page1" aria-label="A &quot;B&quot; &amp; C"></span>',
        )
        self.files.save_text("target-3.zst", "")
        self.files.save_text("target-4.zst", "Translation without local original")

        with (
            patch.object(binder, "ctx", self.context),
            patch.object(self.files, "load_text", wraps=self.files.load_text) as load_text,
        ):
            binder.make_epub(self.work, self.artifact, signal=Event())
        self.assertEqual(load_text.call_args_list, [call("target-1.zst"), call("target-3.zst")])

        with ZipFile(self.output) as archive:
            self.assertEqual(
                archive.namelist(),
                [
                    "mimetype",
                    "META-INF/container.xml",
                    "EPUB/content.opf",
                    "EPUB/style.css",
                    "EPUB/cover.jpg",
                    "EPUB/cover.xhtml",
                    "EPUB/front.xhtml",
                    "EPUB/intro.xhtml",
                    "EPUB/volume_001.xhtml",
                    "EPUB/chapter_00001.xhtml",
                    "EPUB/chapter_00002.xhtml",
                    "EPUB/chapter_00003.xhtml",
                    "EPUB/toc.ncx",
                    "EPUB/nav.xhtml",
                    "EPUB/images/illustration.jpg",
                ],
            )
            self.assertEqual(archive.getinfo("mimetype").compress_type, ZIP_STORED)
            self.assertEqual(archive.read("EPUB/cover.jpg"), b"cover bytes")
            self.assertEqual(archive.read("EPUB/images/illustration.jpg"), b"illustration bytes")

            package = ElementTree.fromstring(archive.read("EPUB/content.opf"))
            self.assertEqual(package.findtext(".//dc:title", namespaces=NS), "A & B")
            self.assertEqual(package.findtext(".//dc:language", namespaces=NS), "fr")
            self.assertEqual(package.findtext(".//dc:creator", namespaces=NS), "Book Author")
            self.assertEqual(
                package.findtext(".//opf:meta[@property='dcterms:alternative']", namespaces=NS),
                "Other title",
            )
            self.assertEqual(
                package.findtext(".//opf:meta[@property='group-position']", namespaces=NS), "3"
            )
            manifest = {item.attrib["id"]: item for item in package.findall(".//opf:item", NS)}
            self.assertEqual(manifest["cover-img"].attrib["properties"], "cover-image")
            spine = package.find("opf:spine", NS)
            self.assertEqual(spine.attrib["page-progression-direction"], "rtl")
            self.assertEqual(
                [manifest[item.attrib["idref"]].attrib["href"] for item in spine],
                [
                    "cover.xhtml",
                    "front.xhtml",
                    "intro.xhtml",
                    "nav.xhtml",
                    "volume_001.xhtml",
                    "chapter_00001.xhtml",
                    "chapter_00002.xhtml",
                    "chapter_00003.xhtml",
                ],
            )

            nav = ElementTree.fromstring(archive.read("EPUB/nav.xhtml"))
            self.assertEqual(
                [
                    (link.attrib["href"], link.text)
                    for link in nav.findall(".//x:nav[@epub:type='toc']//x:a", NS)
                ],
                [
                    ("front.xhtml", "Front Page"),
                    ("intro.xhtml", "Intro Page"),
                    ("volume_001.xhtml", "Volume One"),
                    ("chapter_00001.xhtml", "Chapitre I"),
                    ("chapter_00002.xhtml", "Chapter II"),
                    ("chapter_00003.xhtml", "Chapitre III"),
                ],
            )
            self.assertEqual(
                [
                    (link.attrib["href"], link.text)
                    for link in nav.findall(".//x:nav[@epub:type='page-list']//x:a", NS)
                ],
                [("chapter_00001.xhtml#page1", 'A "B" & C')],
            )
            chapter = ElementTree.fromstring(archive.read("EPUB/chapter_00001.xhtml"))
            self.assertEqual(chapter.findtext(".//x:h1", namespaces=NS), "Chapitre I")
            self.assertEqual(chapter.findtext(".//x:em", namespaces=NS), "mis en forme")
            self.assertEqual(chapter.find(".//x:link", NS).attrib["href"], "style.css")
            self.assertEqual(chapter.find(".//x:img", NS).attrib["src"], "images/illustration.jpg")
            for serial in (2, 3):
                chapter = ElementTree.fromstring(archive.read(f"EPUB/chapter_{serial:05}.xhtml"))
                self.assertEqual(chapter.findtext(".//x:em", namespaces=NS), "No content available")

    def test_cancel_during_export_keeps_previous_output_and_stops_reading(self) -> None:
        self.novel.cover_available = False
        self.files.save(self.artifact.output_file, b"previous artifact")
        self.files.save_text("original-1.zst", "<p>First chapter</p>")
        signal = Event()
        load_text = self.files.load_text

        def load_and_cancel(path: str) -> str:
            content = load_text(path)
            signal.set()
            return content

        with (
            patch.object(binder, "ctx", self.context),
            patch.object(self.files, "load_text", side_effect=load_and_cancel) as load,
        ):
            with self.assertRaises(AbortedException):
                binder.make_epub(self.work, self.artifact, signal=signal)
        self.assertEqual(load.call_args_list, [call("original-1.zst")])
        self.assertEqual(self.output.read_bytes(), b"previous artifact")


if __name__ == "__main__":
    unittest.main()
