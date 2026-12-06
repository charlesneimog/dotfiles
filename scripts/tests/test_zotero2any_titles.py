"""Offline title regressions: python -m unittest discover -s scripts/tests."""

import contextlib
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "zotero2any_titles", Path(__file__).resolve().parents[1] / "zotero2any.py"
)
zotero = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zotero)


class LocalObject:
    def __init__(self, name, type):
        self.name = name
        self.type = type
        self.properties = {}
        self.blocks = []

    def add_title2(self, text):
        self.blocks.append(SimpleNamespace(type="heading_2", text=text))

    def add_quote(self, text):
        self.blocks.append(SimpleNamespace(type="quote", text=text))


class ZoteroTitleTests(unittest.TestCase):
    def setUp(self):
        zotero.item_cache.clear()
        self.items = {
            "PAPER": {
                "key": "PAPER",
                "itemType": "journalArticle",
                "title": "The <i>publication</i> title",
                "creators": [{"creatorType": "author", "name": "Actual Author"}],
                "date": "2024-02-01",
                "DOI": "10.1234/paper",
                "publicationTitle": "Actual Journal",
                "abstractNote": "<p>First <i>abstract</i> paragraph &amp; detail.</p>"
                "<p>Second&nbsp;paragraph.<br>Last line.</p>",
            },
            "PDF1": {
                "key": "PDF1",
                "itemType": "attachment",
                "parentItem": "PAPER",
                "title": "download-123.pdf",
            },
            "PDF2": {
                "key": "PDF2",
                "itemType": "attachment",
                "parentItem": "PAPER",
                "title": "another-copy.pdf",
            },
        }
        self.requested = []

        def get(url, **kwargs):
            key = url.rsplit("/", 1)[-1]
            self.requested.append(key)
            return SimpleNamespace(
                status_code=200 if key in self.items else 404,
                raise_for_status=lambda: None,
                json=lambda: {"data": self.items[key]},
            )

        self.session_patch = patch.object(zotero.session, "get", side_effect=get)
        self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        self.addCleanup(zotero.item_cache.clear)

    def saved_note(self, key="PDF1", name="old-download.pdf", **values):
        return {
            "document_key": key,
            "name": name,
            "text": "A highlight",
            "page": "1",
            "color": "yellow",
            "author": [],
            "year": None,
            "doi": "",
            "journal": "",
            **values,
        }

    def raw_annotation(self, key="ANNOTATION1", parent="PDF1", text="A highlight"):
        return {
            "data": {
                "key": key,
                "parentItem": parent,
                "annotationText": text,
                "annotationPageLabel": "1",
                "annotationColor": "#ffd400",
            }
        }

    def collect(self, raw):
        with patch.object(zotero, "fetch_annotations", return_value=raw):
            with contextlib.redirect_stdout(io.StringIO()):
                return zotero.collect_annotations()

    def build(self, notes):
        with contextlib.redirect_stdout(io.StringIO()):
            return zotero.build_pages(notes, SimpleNamespace(Object=LocalObject))

    def test_fresh_annotation_uses_publication_title_and_metadata(self):
        for kind in ("journalArticle", "book"):
            with self.subTest(kind=kind):
                self.items["PAPER"]["itemType"] = kind
                zotero.item_cache.clear()
                note = self.collect([self.raw_annotation()])[0]
                self.assertEqual(note["name"], "The publication title")
                self.assertEqual(note["document_key"], "PAPER")
                self.assertEqual(note["author"], ["Actual Author"])
                self.assertEqual(note["year"], 2024)
                self.assertEqual(note["doi"], "10.1234/paper")
                self.assertEqual(note["previous_names"], ["download-123.pdf"])
                self.assertEqual(
                    note["abstract"],
                    "First abstract paragraph & detail. Second paragraph. Last line.",
                )
                self.assertEqual(self.build([note])[0].description, note["abstract"])

    def test_saved_attachment_key_refreshes_fully_populated_record(self):
        note = self.saved_note(author=["PDF Author"], year=1990, doi="wrong", journal="PDF")
        zotero.enrich_annotations([note])
        self.assertEqual(note["name"], "The publication title")
        self.assertEqual(note["document_key"], "PAPER")
        self.assertEqual(note["author"], ["Actual Author"])
        self.assertEqual(note["year"], 2024)
        self.assertEqual(note["doi"], "10.1234/paper")
        self.assertEqual(note["journal"], "Actual Journal")
        self.assertEqual(note["previous_names"], ["old-download.pdf", "download-123.pdf"])
        self.assertEqual(note["abstract"], self.build([note])[0].description)

    def test_bibliographic_title_refresh_preserves_explicit_metadata(self):
        note = self.saved_note(
            key="PAPER", name="An earlier publication title", author=["Saved Author"],
            year=1999, doi="saved-doi", journal="Saved Journal"
        )
        zotero.enrich_annotations([note])
        self.assertEqual(note["name"], "The publication title")
        self.assertEqual(note["previous_names"], ["An earlier publication title"])
        self.assertEqual(note["author"], ["Saved Author"])
        self.assertEqual(note["year"], 1999)
        self.assertEqual(note["doi"], "saved-doi")
        self.assertEqual(note["journal"], "Saved Journal")
        self.assertEqual(self.requested, ["PAPER"])

    def test_saved_bibliographic_record_refreshes_abstract(self):
        note = self.saved_note(key="PAPER", abstract="An outdated saved abstract")
        zotero.enrich_annotations([note])
        self.assertEqual(
            note["abstract"],
            "First abstract paragraph & detail. Second paragraph. Last line.",
        )
        self.assertEqual(self.build([note])[0].description, note["abstract"])
        self.assertNotIn("abstract", self.build([note])[0].properties)

    def test_missing_abstract_leaves_description_empty(self):
        del self.items["PAPER"]["abstractNote"]
        note = self.collect([self.raw_annotation()])[0]
        self.assertEqual(note["abstract"], "")
        self.assertEqual(self.build([note])[0].description, "")
        saved = self.saved_note(key="PAPER", abstract="An outdated saved abstract")
        zotero.enrich_annotations([saved])
        self.assertEqual(saved["abstract"], "")
        self.assertEqual(self.build([saved])[0].description, "")

    def test_saved_attachment_abstract_uses_bibliographic_parent(self):
        self.items["PDF1"]["abstractNote"] = "Attachment details"
        note = self.saved_note(abstract="Saved PDF details")
        zotero.enrich_annotations([note])
        self.assertEqual(
            note["abstract"],
            "First abstract paragraph & detail. Second paragraph. Last line.",
        )

    def test_missing_source_preserves_saved_abstract(self):
        note = self.saved_note(key="MISSING", abstract="A valid saved abstract")
        zotero.enrich_annotations([note])
        self.assertEqual(note["abstract"], "A valid saved abstract")
        self.assertEqual(self.build([note])[0].description, "A valid saved abstract")

    def test_attachment_without_available_parent_preserves_saved_abstract(self):
        self.items["PDF1"]["parentItem"] = "MISSING"
        note = self.saved_note(abstract="A valid saved publication abstract")
        zotero.enrich_annotations([note])
        self.assertEqual(note["abstract"], "A valid saved publication abstract")

    def test_abstract_preserves_encoded_literal_font_markup(self):
        self.items["PAPER"]["abstractNote"] = (
            "<p>Literal &lt;font color=&quot;red&quot;&gt;example&lt;/font&gt; "
            "&amp; <font color='blue'>formatted text</font>.</p>"
        )
        note = self.saved_note(key="PAPER")
        zotero.enrich_annotations([note])
        self.assertEqual(
            note["abstract"],
            'Literal <font color="red">example</font> & formatted text.',
        )

    def test_saved_attachments_group_under_parent_and_cache_item_reads(self):
        notes = [
            self.saved_note(name="first.pdf"),
            self.saved_note(key="PDF2", name="second.pdf", text="Another highlight"),
            self.saved_note(text="A third highlight"),
        ]
        zotero.enrich_annotations(notes)
        pages = self.build(notes)
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].name, "The publication title")
        self.assertEqual(pages[0].properties["document_key"], "PAPER")
        self.assertEqual(sum(b.type == "quote" for b in pages[0].blocks), 3)
        self.assertEqual(pages[0]._previous_names, [
            "first.pdf", "download-123.pdf", "second.pdf", "another-copy.pdf", "old-download.pdf"
        ])
        self.assertCountEqual(self.requested, ["PDF1", "PAPER", "PDF2"])

    def test_fresh_attachments_group_under_same_publication(self):
        notes = self.collect([
            self.raw_annotation(),
            self.raw_annotation(key="ANNOTATION2", parent="PDF2", text="Another highlight"),
        ])
        pages = self.build(notes)
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0]._previous_names, ["download-123.pdf", "another-copy.pdf"])
        self.assertCountEqual(self.requested, ["PDF1", "PAPER", "PDF2"])

    def test_missing_parent_keeps_saved_title_and_metadata(self):
        self.items["PDF1"]["parentItem"] = "MISSING"
        note = self.saved_note(name="My standalone document", author=["Saved Author"])
        zotero.enrich_annotations([note])
        self.assertEqual(note["name"], "My standalone document")
        self.assertEqual(note["document_key"], "PDF1")
        self.assertEqual(note["author"], ["Saved Author"])
        self.assertNotIn("previous_names", note)

    def test_fresh_standalone_attachment_keeps_available_title(self):
        del self.items["PDF1"]["parentItem"]
        note = self.collect([self.raw_annotation()])[0]
        self.assertEqual(note["name"], "download-123.pdf")
        self.assertEqual(note["document_key"], "PDF1")
        self.assertEqual(note["author"], [])

    def test_missing_bibliographic_metadata_is_backfilled(self):
        note = self.saved_note(key="PAPER", name="The publication title")
        del note["year"]
        zotero.enrich_annotations([note])
        self.assertEqual(note["year"], 2024)
        self.assertEqual(note["author"], [])

    def test_repeated_enrichment_keeps_prior_names_without_duplicates(self):
        note = self.saved_note()
        zotero.enrich_annotations([note])
        zotero.enrich_annotations([note])
        self.assertEqual(note["previous_names"], ["old-download.pdf", "download-123.pdf"])
        self.assertCountEqual(self.requested, ["PDF1", "PAPER"])


if __name__ == "__main__":
    unittest.main()
