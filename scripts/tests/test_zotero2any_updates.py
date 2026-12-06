"""Offline import/update regressions: python -m unittest discover -s scripts/tests."""

import contextlib
from copy import deepcopy
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "zotero2any_updates", Path(__file__).resolve().parents[1] / "zotero2any.py"
)
zotero = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zotero)


class Block:
    def __init__(self, type, text, id=None, background_color="", indent=0):
        self.type = type
        self.text = text
        self.id = id
        self.background_color = background_color
        self.indent = indent

    def to_dict(self, for_create=False):
        result = {"type": self.type, "text": self.text}
        if self.id is not None and not for_create:
            result["id"] = self.id
        if self.background_color:
            result["background_color"] = self.background_color
        if self.indent:
            result["indent"] = self.indent
        return result


class Page:
    """Apply the documented patch operations to check their resulting order."""

    def __init__(self, name="Publication title", type="page", blocks=None, properties=None,
                 description=zotero.IMPORT_DESCRIPTION):
        self.id = "existing-page"
        self.name = name
        self.type = type
        self.blocks = list(blocks or [])
        self.properties = dict(properties or {})
        self.description = description
        self.patch_calls = []
        self._inserted = 0

    def _property_values(self):
        return self.properties.copy()

    def patch(self, ops, **kwargs):
        self.patch_calls.append((deepcopy(ops), kwargs))
        if kwargs.get("dry_run") == "true":
            return
        for op in ops:
            if op["op"] == "delete_block":
                self.blocks = [b for b in self.blocks if b.id != op["id"]]
            elif op["op"] == "update_block":
                block = next(b for b in self.blocks if b.id == op["id"])
                for key, value in op["set"].items():
                    setattr(block, key, value)
            elif op["op"] == "set_properties":
                for key, value in op.get("set", {}).items():
                    if key in ("name", "description"):
                        setattr(self, key, value)
                    else:
                        self.properties[key] = value
                for key in op.get("unset", []):
                    self.properties.pop(key, None)
            elif op["op"] == "insert_blocks":
                if "before" in op:
                    index = next(i for i, b in enumerate(self.blocks) if b.id == op["before"])
                elif "after" in op:
                    index = next(i for i, b in enumerate(self.blocks) if b.id == op["after"]) + 1
                else:
                    index = len(self.blocks)
                inserted = []
                for data in op["blocks"]:
                    self._inserted += 1
                    inserted.append(Block(**data, id=f"inserted-{self._inserted}"))
                self.blocks[index:index] = inserted
            else:
                raise AssertionError(f"Unexpected operation: {op!r}")


CLIENT = SimpleNamespace(
    Object=Page, Text=lambda text: Block("paragraph", text)
)


def heading(page, id=None):
    return Block("heading_2", f"Page {page}", id)


def quote(text, id=None, color=None, background_color=""):
    if color:
        text = f'<font color="{color}">{zotero.literal_text(text)}</font>'
    return Block("quote", text, id, background_color)


class SourceTrackingPropertyTests(unittest.TestCase):
    def setUp(self):
        self.properties = [
            SimpleNamespace(name=name, key=field, format=fmt)
            for field, (name, fmt) in zotero.BIBLIOGRAPHIC_PROPERTIES.items()
        ]
        self.created = []

        def create(definition):
            self.created.append(definition)
            return definition

        self.space = SimpleNamespace(
            name="Test space", get_properties=lambda **kwargs: self.properties,
            create_property=create,
        )
        self.client = SimpleNamespace(Property=SimpleNamespace(
            from_format=lambda name, fmt: SimpleNamespace(name=name, format=fmt)
        ))
        self.page = Page(properties={"document_key": "PAPER", "year": 2024})

    def test_tracking_property_is_created_and_source_key_remapped(self):
        keys = zotero.bind_page_properties(self.space, [self.page], self.client)
        self.assertEqual([p.key for p in self.created], ["zotero_document_key"])
        self.assertEqual(keys["document_key"], "zotero_document_key")
        self.assertEqual(self.page.properties, {
            "zotero_document_key": "PAPER", "year": 2024,
        })

    def test_existing_tracking_property_uses_space_specific_key(self):
        self.properties.append(SimpleNamespace(
            name="Zotero document key", key="space_source_key", format="text"
        ))
        keys = zotero.bind_page_properties(
            self.space, [self.page], self.client, dry_run=True
        )
        self.assertEqual(self.created, [])
        self.assertEqual(keys["document_key"], "space_source_key")
        self.assertEqual(self.page.properties["space_source_key"], "PAPER")

    def test_missing_tracking_property_dry_run_preserves_page(self):
        with self.assertRaisesRegex(RuntimeError, "Zotero document key"):
            zotero.bind_page_properties(
                self.space, [self.page], self.client, dry_run=True
            )
        self.assertEqual(self.created, [])
        self.assertEqual(self.page.properties["document_key"], "PAPER")


class AdditiveUpdateTests(unittest.TestCase):
    def operations(self, current, expected):
        return zotero.update_operations(current, expected, CLIENT, "author_objects")

    def assert_applies(self, current, expected, ops, original_ids):
        current.patch(ops)
        self.assertEqual(zotero.content_signature(current), zotero.content_signature(expected))
        self.assertTrue(zotero.metadata_matches(current, expected))
        self.assertEqual(
            [b.id for b in current.blocks if b.id in original_ids], original_ids
        )

    def test_new_middle_and_tail_page_groups_preserve_existing_blocks(self):
        current = Page(blocks=[
            heading(1, "h1"), quote("First", "q1", background_color="yellow"),
            heading(3, "h3"), quote("Third", "q3"),
        ])
        expected = Page(blocks=[
            heading(1), quote("First", color="yellow"),
            heading(2), quote("Second", color="red"),
            heading(3), quote("Third", color="blue"),
            heading(4), quote("Fourth", color="lime"),
        ])
        pairs = zotero.additive_block_pairs(current.blocks, expected.blocks, expected.name)
        self.assertEqual([(old.id, pos) for old, pos in pairs], [
            ("h1", 0), ("q1", 1), ("h3", 4), ("q3", 5),
        ])
        insertions = zotero.insert_missing_blocks(pairs, expected.blocks)
        self.assertEqual([op.get("before") for op in insertions], ["h3", None])
        self.assertEqual(insertions[1]["after"], "q3")
        self.assertTrue(all("id" not in b for op in insertions for b in op["blocks"]))
        self.assert_applies(current, expected, self.operations(current, expected), ["h1", "q1", "h3", "q3"])

    def test_new_quote_on_existing_page_is_inserted_before_later_quote(self):
        current = Page(blocks=[heading(1, "h1"), quote("First", "q1"), quote("Third", "q3")])
        expected = Page(blocks=[
            heading(1), quote("First", color="yellow"),
            quote("Second", color="red"), quote("Third", color="blue"),
        ])
        ops = self.operations(current, expected)
        insertions = [op for op in ops if op["op"] == "insert_blocks"]
        self.assertEqual(len(insertions), 1)
        self.assertEqual(insertions[0]["before"], "q3")
        self.assert_applies(current, expected, ops, ["h1", "q1", "q3"])

    def test_repeated_quote_on_different_pages_keeps_page_alignment(self):
        current = Page(blocks=[heading(2, "h2"), quote("Repeated", "q2")])
        expected = Page(blocks=[
            heading(1), quote("Repeated", color="red"),
            heading(2), quote("Repeated", color="blue"),
        ])
        pairs = zotero.additive_block_pairs(current.blocks, expected.blocks, expected.name)
        self.assertEqual([(old.id, pos) for old, pos in pairs], [("h2", 2), ("q2", 3)])
        self.assert_applies(current, expected, self.operations(current, expected), ["h2", "q2"])

    def test_empty_import_can_receive_all_blocks(self):
        current = Page()
        expected = Page(blocks=[heading(1), quote("First", color="yellow")])
        ops = self.operations(current, expected)
        self.assertEqual([op["op"] for op in ops], ["insert_blocks"])
        self.assert_applies(current, expected, ops, [])

    def test_large_middle_and_tail_additions_respect_api_limit_and_order(self):
        current = Page(blocks=[
            heading(1, "h1"), quote("First", "q1"),
            heading(3, "h3"), quote("Third", "q3"),
        ])
        expected = Page(blocks=[
            heading(1), quote("First", color="yellow"), heading(2),
            *(quote(f"Middle {i}", color="blue") for i in range(520)),
            heading(3), quote("Third", color="red"), heading(4),
            *(quote(f"Tail {i}", color="lime") for i in range(520)),
        ])
        ops = self.operations(current, expected)
        insertions = [op for op in ops if op["op"] == "insert_blocks"]
        self.assertEqual(len(insertions), 6)
        self.assertTrue(all(1 <= len(op["blocks"]) <= 256 for op in insertions))
        self.assert_applies(current, expected, ops, ["h1", "q1", "h3", "q3"])

    def test_changed_or_removed_existing_content_is_refused(self):
        cases = {
            "changed heading": [heading(9, "h1"), quote("First", "q1")],
            "removed quote": [heading(1, "h1"), quote("First", "q1"), quote("Removed", "q2")],
            "user paragraph": [heading(1, "h1"), quote("First", "q1"), Block("paragraph", "My note", "note")],
            "edited quote during addition": [heading(1, "h1"), quote("Edited by user", "q1")],
            "nested quote": [heading(1, "h1"), Block("quote", "First", "q1", indent=1)],
        }
        for label, blocks in cases.items():
            with self.subTest(label=label):
                current = Page(blocks=blocks)
                expected = Page(blocks=[heading(1), quote("First", color="yellow")])
                if label in ("edited quote during addition", "nested quote"):
                    expected.blocks.append(quote("New quote", color="blue"))
                with self.assertRaisesRegex(RuntimeError, "refusing to overwrite"):
                    self.operations(current, expected)
                self.assertEqual(current.patch_calls, [])

    def test_quote_color_and_legacy_author_migrations_are_preserved(self):
        text = "A *literal* quotation"
        current = Page(blocks=[
            Block("paragraph", "Authors: Jane Doe", "authors"),
            heading(1, "h1"), quote(text, "q1", background_color="yellow"),
        ], properties={"legacy_author": "Jane Doe", "author_objects": []})
        expected = Page(blocks=[heading(1), quote(text, color="blue")], properties={"author_objects": ["jane-id"], "year": 2024})
        expected._author_names = ["Jane Doe"]
        expected._legacy_author_keys = ["legacy_author"]
        ops = self.operations(current, expected)
        self.assertIn({"op": "delete_block", "id": "authors"}, ops)
        self.assertIn({"op": "set_properties", "set": {"author_objects": ["jane-id"], "year": 2024}, "unset": ["legacy_author"]}, ops)
        self.assert_applies(current, expected, ops, ["h1", "q1"])
        self.assertEqual(current.blocks[-1].background_color, "")

    def test_wrong_title_is_metadata_mismatch_and_renamed_by_patch(self):
        current = Page(name="download.pdf", blocks=[heading(1, "h1"), quote("First", "q1", color="yellow")])
        expected = Page(blocks=[heading(1), quote("First", color="yellow")])
        self.assertFalse(zotero.metadata_matches(current, expected))
        ops = self.operations(current, expected)
        self.assertEqual(ops, [{"op": "set_properties", "set": {"name": expected.name}}])
        self.assert_applies(current, expected, ops, ["h1", "q1"])

    def test_changed_quote_with_same_title_keeps_explicit_update_behavior(self):
        current = Page(blocks=[heading(1, "h1"), quote("Earlier quote text", "q1")])
        expected = Page(blocks=[heading(1), quote("Current quote text", color="yellow")])
        self.assert_applies(current, expected, self.operations(current, expected), ["h1", "q1"])

    def test_wrong_title_with_unrelated_same_shape_content_is_refused(self):
        current = Page(name="download.pdf", blocks=[heading(1, "h1"), quote("A different paper", "q1")])
        expected = Page(blocks=[heading(1), quote("First", color="yellow")])
        with self.assertRaisesRegex(RuntimeError, "refusing to overwrite"):
            self.operations(current, expected)
        self.assertEqual(current.patch_calls, [])

    def test_title_and_legacy_import_description_migrate_to_abstract(self):
        current = Page(name="download.pdf", blocks=[heading(1, "h1"), quote("First", "q1", color="yellow")])
        expected = Page(blocks=[heading(1), quote("First", color="yellow")], description="The paper's abstract.")
        self.assertFalse(zotero.metadata_matches(current, expected))
        ops = self.operations(current, expected)
        self.assertEqual(ops, [{"op": "set_properties", "set": {
            "name": expected.name, "description": expected.description,
        }}])
        self.assert_applies(current, expected, ops, ["h1", "q1"])
        self.assertEqual(current.description, expected.description)

    def test_description_difference_alone_is_metadata_mismatch(self):
        current = Page(blocks=[heading(1, "h1"), quote("First", "q1", color="yellow")])
        expected = Page(blocks=[heading(1), quote("First", color="yellow")], description="The paper's abstract.")
        self.assertFalse(zotero.metadata_matches(current, expected))
        self.assert_applies(current, expected, self.operations(current, expected), ["h1", "q1"])


class ExportTitleMigrationTests(unittest.TestCase):
    def export(self, update_existing, dry_run=False, unrelated=False,
               description=None, tracked=False, current_description=None,
               repeat=False):
        self.current = Page(name="download.pdf", blocks=[heading(1, "h1"), quote("First", "q1", color="yellow")])
        self.expected = Page(blocks=[heading(1), quote("First", color="yellow")])
        if unrelated:
            self.current.blocks[-1].text = "An unrelated paper"
        if description is not None:
            self.expected.description = description
        if current_description is not None:
            self.current.description = current_description
        property_keys = {"author": "author_objects"}
        if tracked:
            property_keys["document_key"] = "zotero_document_key"
            self.current.properties["zotero_document_key"] = "PAPER"
            self.expected.properties["zotero_document_key"] = "PAPER"
            self.expected._document_key_property = "zotero_document_key"
        # Duplicate aliases must still resolve to one existing object.
        self.expected._previous_names = ["download.pdf", "download.pdf"]
        if tracked:
            self.expected._previous_names = []
        pages = [self.expected]
        if repeat:
            repeated = deepcopy(self.expected)
            repeated._previous_names = []
            pages.append(repeated)
        self.created = []
        self.list_filters = []

        def get_objects(**kwargs):
            self.list_filters.append(kwargs["filters"])
            return [self.current]

        def create(obj, **kwargs):
            self.created.append(obj)
            result = deepcopy(obj)
            result.id = f"created-{len(self.created)}"
            return result

        space = SimpleNamespace(
            id="space-id", name="Test space",
            get_objects=get_objects,
            get_object=lambda id: self.current,
            create_object=create,
        )
        anytype = SimpleNamespace(auth=lambda: None, get_space=lambda id: space)
        client = SimpleNamespace(**vars(CLIENT), Anytype=lambda: anytype)
        args = SimpleNamespace(space_id=space.id, dry_run=dry_run, update_existing=update_existing)
        with contextlib.redirect_stdout(io.StringIO()):
            with patch.object(zotero, "bind_page_properties", return_value=property_keys):
                with patch.object(zotero, "bind_human_authors"):
                    zotero._export_pages(pages, client, args)

    def test_previous_pdf_title_is_renamed_without_creating_duplicate(self):
        self.export(update_existing=True)
        self.assertEqual(self.created, [])
        self.assertEqual(self.current.name, "Publication title")
        self.assertEqual(self.current.patch_calls, [([
            {"op": "set_properties", "set": {"name": "Publication title"}}
        ], {})])
        self.assertTrue(zotero.metadata_matches(self.current, self.expected))

    def test_previous_pdf_title_requires_update_flag_before_rename(self):
        with self.assertRaisesRegex(RuntimeError, "Use --update-existing"):
            self.export(update_existing=False)
        self.assertEqual(self.created, [])
        self.assertEqual(self.current.name, "download.pdf")
        self.assertEqual(self.current.patch_calls, [])

    def test_previous_pdf_title_rename_dry_run_does_not_mutate(self):
        self.export(update_existing=True, dry_run=True)
        self.assertEqual(self.created, [])
        self.assertEqual(self.current.name, "download.pdf")
        self.assertEqual(self.current.patch_calls[0][1], {"dry_run": "true"})

    def test_alias_does_not_rename_unrelated_same_shape_page(self):
        self.export(update_existing=True, unrelated=True)
        self.assertEqual([obj.name for obj in self.created], ["Publication title"])
        self.assertEqual(self.current.name, "download.pdf")
        self.assertEqual(self.current.patch_calls, [])

    def test_legacy_description_is_replaced_by_abstract_on_existing_page(self):
        self.export(update_existing=True, description="The paper's abstract.")
        self.assertEqual(self.created, [])
        self.assertEqual(self.current.description, "The paper's abstract.")
        self.assertTrue(zotero.metadata_matches(self.current, self.expected))

    def test_abstract_description_dry_run_leaves_existing_page_unchanged(self):
        self.export(update_existing=True, dry_run=True, description="The paper's abstract.")
        self.assertEqual(self.created, [])
        self.assertEqual(self.current.name, "download.pdf")
        self.assertEqual(self.current.description, zotero.IMPORT_DESCRIPTION)
        self.assertEqual(self.current.patch_calls[0][1], {"dry_run": "true"})
        self.assertEqual(self.current.patch_calls[0][0], [{
            "op": "set_properties", "set": {
                "name": "Publication title", "description": "The paper's abstract.",
            },
        }])

    def test_document_key_finds_page_after_abstract_and_title_changes(self):
        self.export(update_existing=True, tracked=True,
                    current_description="An earlier abstract.",
                    description="The paper's abstract.")
        self.assertEqual(self.created, [])
        self.assertTrue(zotero.metadata_matches(self.current, self.expected))
        self.assertIn("zotero_document_key", self.list_filters[0]["fields"])

    def test_renamed_page_is_reindexed_before_next_document(self):
        self.export(update_existing=True, repeat=True)
        self.assertEqual(self.created, [])
        self.assertEqual(len(self.current.patch_calls), 1)


class ExportDocumentIdentityTests(unittest.TestCase):
    def export(self, current, pages, dry_run=False):
        self.created = []
        existing = current if isinstance(current, list) else [current]

        def create(obj, **kwargs):
            self.created.append((obj, kwargs))
            result = deepcopy(obj)
            result.id = f"created-{len(self.created)}"
            return result

        space = SimpleNamespace(
            id="space-id", name="Test space",
            get_objects=lambda **kwargs: existing,
            get_object=lambda id: next(obj for obj in existing if obj.id == id),
            create_object=create,
        )
        anytype = SimpleNamespace(auth=lambda: None, get_space=lambda id: space)
        client = SimpleNamespace(**vars(CLIENT), Anytype=lambda: anytype)
        args = SimpleNamespace(space_id=space.id, dry_run=dry_run, update_existing=True)
        property_keys = {"author": "author_objects", "document_key": "zotero_document_key"}
        for page in pages:
            page._document_key_property = "zotero_document_key"
        with contextlib.redirect_stdout(io.StringIO()):
            with patch.object(zotero, "bind_page_properties", return_value=property_keys):
                with patch.object(zotero, "bind_human_authors"):
                    zotero._export_pages(pages, client, args)

    def paper(self, name, key):
        page = Page(name=name, blocks=[heading(1), quote("Shared quotation", color="yellow")],
                    properties={"zotero_document_key": key}, description="A paper abstract.")
        page._previous_names = ["PDF"]
        return page

    def test_shared_pdf_alias_is_claimed_by_only_one_publication(self):
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run):
                current = Page(name="PDF", blocks=[heading(1, "h1"), quote("Shared quotation", "q1", color="yellow")])
                first = self.paper("First paper", "PAPER1")
                second = self.paper("Second paper", "PAPER2")
                self.export(current, [first, second], dry_run=dry_run)
                self.assertEqual(len(current.patch_calls), 1)
                self.assertEqual([obj.name for obj, _ in self.created], ["Second paper"])
                self.assertEqual(self.created[0][1], {"dry_run": "true"} if dry_run else {})
                self.assertEqual(current.name, "PDF" if dry_run else "First paper")

    def test_matching_title_cannot_override_different_document_key(self):
        current = self.paper("Publication title", "OTHER")
        current.blocks[0].id = "h1"
        current.blocks[1].id = "q1"
        expected = self.paper("Publication title", "PAPER")
        self.export(current, [expected])
        self.assertEqual(current.patch_calls, [])
        self.assertEqual(current.properties["zotero_document_key"], "OTHER")
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.created[0][0].properties["zotero_document_key"], "PAPER")

    def legacy_pdf(self, id, text):
        result = Page(name="PDF", blocks=[heading(1, "h1"), quote(text, "q1", color="yellow")])
        result.id = id
        return result

    def test_ambiguous_pdf_name_selects_only_content_compatible_publication(self):
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run):
                unrelated = self.legacy_pdf("unrelated", "An unrelated quotation")
                compatible = self.legacy_pdf("compatible", "Shared quotation")
                expected = self.paper("Publication title", "PAPER")
                self.export([unrelated, compatible], [expected], dry_run=dry_run)
                self.assertEqual(self.created, [])
                self.assertEqual(unrelated.name, "PDF")
                self.assertEqual(unrelated.patch_calls, [])
                self.assertEqual(len(compatible.patch_calls), 1)
                self.assertEqual(compatible.name, "PDF" if dry_run else "Publication title")

    def test_unrelated_pdf_candidates_are_preserved_and_new_paper_is_created(self):
        unrelated = [self.legacy_pdf("first", "A quotation from another paper"),
                     self.legacy_pdf("second", "A completely different quotation")]
        expected = self.paper("Publication title", "PAPER")
        self.export(unrelated, [expected])
        self.assertEqual([obj.name for obj, _ in self.created], ["Publication title"])
        self.assertTrue(all(obj.name == "PDF" and not obj.patch_calls for obj in unrelated))

    def test_multiple_content_compatible_aliases_still_require_resolution(self):
        compatible = [self.legacy_pdf("first", "Shared quotation"),
                      self.legacy_pdf("second", "Shared quotation")]
        expected = self.paper("Publication title", "PAPER")
        with self.assertRaisesRegex(RuntimeError, "preserve existing edits"):
            self.export(compatible, [expected])
        self.assertEqual(self.created, [])
        self.assertTrue(all(obj.name == "PDF" and not obj.patch_calls for obj in compatible))


if __name__ == "__main__":
    unittest.main()
