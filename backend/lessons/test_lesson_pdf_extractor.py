"""Extractor boundary tests without model downloads or OCR services."""

from contextlib import redirect_stdout
from io import StringIO
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from lessons.services.lesson_pdf_extractor import (
    _recover_layout_boundaries, extract_lesson_pdf_blocks,
)


class Picture(SimpleNamespace):
    pass


class Table(SimpleNamespace):
    pass


class ListItem(SimpleNamespace):
    pass


class ListGroup(SimpleNamespace):
    pass


def provenance(*pages):
    return [SimpleNamespace(page_no=page) for page in pages]


def text_item(text, *pages):
    return SimpleNamespace(text=text, label="text", prov=provenance(*pages), self_ref="#/texts/test")


class LessonPdfExtractorTests(TestCase):
    def extract(self, items):
        document = Mock()
        document.iterate_items.return_value = iter((item, 0) for item in items)
        converter = Mock()
        converter.convert.return_value.document = document
        modules = {}
        for name in (
            "docling", "docling.datamodel", "docling.datamodel.base_models",
            "docling.datamodel.pipeline_options", "docling.document_converter",
            "docling_core", "docling_core.types", "docling_core.types.doc",
        ):
            modules[name] = ModuleType(name)
        modules["docling.datamodel.base_models"].InputFormat = SimpleNamespace(PDF="pdf")
        options = Mock()
        modules["docling.datamodel.pipeline_options"].PdfPipelineOptions = options
        hierarchy_options = Mock()
        modules["docling.datamodel.pipeline_options"].HeadingHierarchyOptions = hierarchy_options
        layout_options = Mock()
        modules["docling.datamodel.pipeline_options"].LayoutObjectDetectionOptions = layout_options
        modules["docling.document_converter"].DocumentConverter = Mock(return_value=converter)
        modules["docling.document_converter"].PdfFormatOption = Mock()
        modules["docling_core.types.doc"].PictureItem = Picture
        modules["docling_core.types.doc"].TableItem = Table
        modules["docling_core.types.doc"].ListItem = ListItem
        modules["docling_core.types.doc"].ListGroup = ListGroup
        output = StringIO()
        with patch.dict("sys.modules", modules), redirect_stdout(output):
            result = extract_lesson_pdf_blocks("lesson.pdf")
        converter.convert.assert_called_once_with("lesson.pdf")
        self.assertEqual(output.getvalue(), "")
        options.assert_called_once_with(
            generate_picture_images=True, generate_page_images=True,
            do_table_structure=True, do_ocr=True,
        )
        hierarchy_options.assert_called_once_with(enabled=True)
        self.assertIs(
            options.return_value.heading_hierarchy_options,
            hierarchy_options.return_value,
        )
        layout_options.from_preset.assert_called_once_with("layout_egret_xlarge")
        return result

    def test_preserves_detected_heading_levels_without_changing_text_or_order(self):
        items = []
        for level, title in ((1, "Computer Hardware"), (2, "Memory"), (3, "RAM")):
            item = text_item(title, 1)
            item.label = "section_header"
            item.level = level
            items.append(item)
        body = text_item("RAM stores working data.", 1)
        body.level = 99  # A level attribute alone must not turn text into a heading.
        items.append(body)

        blocks, _, _ = self.extract(items)

        self.assertEqual([block["heading_level"] for block in blocks[:3]], [1, 2, 3])
        self.assertNotIn("heading_level", blocks[3])
        self.assertEqual([block["text"] for block in blocks], [item.text for item in items])
        self.assertEqual([block["document_order"] for block in blocks], [0, 1, 2, 3])
        self.assertEqual(blocks[3]["docling_label"], "text")

    def test_does_not_invent_a_level_when_heading_has_none(self):
        heading = text_item("Document title", 1)
        heading.label = "title"

        blocks, _, _ = self.extract([heading])

        self.assertEqual(blocks[0]["docling_label"], "title")
        self.assertNotIn("heading_level", blocks[0])

    def test_no_detected_headings_keeps_text_labels_unchanged(self):
        blocks, _, _ = self.extract([
            text_item("Radio Waves", 8),
            text_item("The transmission of signals through free space.", 8),
        ])

        self.assertEqual([block["docling_label"] for block in blocks], ["text", "text"])
        self.assertTrue(all("heading_level" not in block for block in blocks))

    def test_cleaning_preserves_original_and_skips_empty_items(self):
        blocks, visuals, tables = self.extract([
            text_item(None), text_item("  "), text_item("\uf06c "),
            text_item("  \uf06c Solids keep their shape.  ", 2),
            text_item("A. Solid", 2),
        ])
        self.assertEqual([block["text"] for block in blocks], [
            "Solids keep their shape.", "A. Solid",
        ])
        self.assertEqual(blocks[0]["original_text"], "  \uf06c Solids keep their shape.  ")
        self.assertEqual([block["block_id"] for block in blocks], [0, 1])
        self.assertEqual([block["document_order"] for block in blocks], [3, 4])
        self.assertEqual((visuals, tables), ([], []))

    def test_separates_types_and_retains_interleaved_order(self):
        image = Mock()
        image.save.side_effect = lambda buffer, **kwargs: buffer.write(b"png")
        caption = Mock()
        caption.cref = "#/texts/caption"
        caption.resolve.return_value.text = "Particle diagram"
        table_data = {"num_rows": 1, "num_cols": 1, "table_cells": []}
        table = Table(captions=[], prov=provenance(2, 3), data=Mock(), get_image=Mock(return_value=None))
        table.data.model_dump.return_value = table_data
        blocks, visuals, tables = self.extract([
            text_item("Matter", 1),
            Picture(get_image=Mock(return_value=image), captions=[caption], prov=provenance(1)),
            table,
            text_item("Summary", 3),
        ])
        self.assertEqual([block["document_order"] for block in blocks], [0, 3])
        self.assertEqual(visuals[0]["document_order"], 1)
        self.assertEqual(tables[0]["document_order"], 2)
        self.assertEqual(visuals[0]["before_block_index"], 1)
        self.assertEqual(tables[0]["before_block_index"], 1)
        self.assertEqual(visuals[0]["png_bytes"], b"png")
        self.assertEqual(visuals[0]["caption"], "Particle diagram")
        self.assertEqual(tables[0]["data"], table_data)
        self.assertEqual(tables[0]["pages"], [2, 3])
        table.data.model_dump.assert_called_once_with(mode="json")

    def test_retains_all_pages_and_compatible_first_page(self):
        blocks, _, _ = self.extract([text_item("Spanning text", 2, 3, 3), text_item("No provenance")])
        self.assertEqual(blocks[0]["pages"], [2, 3])
        self.assertEqual(blocks[0]["page"], 2)
        self.assertEqual(blocks[1]["pages"], [])
        self.assertEqual(blocks[1]["page"], 1)

    def test_picture_without_image_is_skipped_without_losing_order(self):
        blocks, visuals, _ = self.extract([
            Picture(get_image=Mock(return_value=None)), text_item("After picture", 1),
        ])
        self.assertEqual(visuals, [])
        self.assertEqual(blocks[0]["document_order"], 1)


class StandaloneHeadingRecoveryTests(TestCase):
    """Use native PDF geometry, without loading any Docling models."""

    def setUp(self):
        import fitz

        self.pdf = fitz.open()
        self.page = self.pdf.new_page(width=612, height=792)
        self.next_ref = 0
        self.addCleanup(lambda: self.pdf.close() if not self.pdf.is_closed else None)

    def text(self, text, y, *, page=None, label="text", underlined=False, coverage=1, x=72):
        import fitz

        page = page or self.page
        page.insert_text((x, y), text, fontsize=12)
        width = fitz.get_text_length(text, fontsize=12)
        if underlined:
            page.draw_line((x, y + 1.5), (x + width * coverage, y + 1.5), width=0.7)
        box = page.search_for(text)[-1]
        bounds = SimpleNamespace(l=box.x0, t=box.y0, r=box.x1, b=box.y1)
        self.next_ref += 1
        return SimpleNamespace(
            text=text, label=label, self_ref=f"#/texts/{self.next_ref}",
            prov=[SimpleNamespace(
                page_no=page.number + 1,
                bbox=SimpleNamespace(to_top_left_origin=lambda _height: bounds),
            )],
        )

    def recover(self, items, *, extract=False):
        import fitz

        # Round-trip in memory so PDF links are visible to the reader too.
        source = fitz.open(stream=self.pdf.tobytes(), filetype="pdf")
        with patch("fitz.open", return_value=source):
            if extract:
                return LessonPdfExtractorTests().extract(items)
            headings, _ = _recover_layout_boundaries("unused.pdf", [(item, 0) for item in items])
            return set(headings)

    def body(self, y=120, *, page=None, label="text"):
        return self.text("These devices perform different tasks in a computer.", y, page=page, label=label)

    def merge(self, *items):
        """Represent Docling merging several native lines into one text region."""
        import fitz

        merged = SimpleNamespace(**vars(items[0]))
        merged.text = " ".join(item.text for item in items)
        box = fitz.Rect()
        for item in items:
            bounds = item.prov[0].bbox.to_top_left_origin(792)
            box |= fitz.Rect(bounds.l, bounds.t, bounds.r, bounds.b)
        bounds = SimpleNamespace(l=box.x0, t=box.y0, r=box.x1, b=box.y1)
        merged.prov = [SimpleNamespace(
            page_no=items[0].prov[0].page_no,
            bbox=SimpleNamespace(to_top_left_origin=lambda _height: bounds),
        )]
        return merged

    def paragraph_fixture(self, *, hyphens=True, spacing=(90, 108, 144, 162)):
        first = "User Interface - It connects users with the system." if hyphens else (
            "The interface connects users with the system."
        )
        second = "Memory Manager - It allocates computer memory." if hyphens else (
            "The memory manager allocates computer memory."
        )
        return [self.text(text, y) for text, y in zip((
            first, "Users can interact through a graphical interface.",
            second, "It also releases memory after use.",
        ), spacing)]

    def test_recovers_paragraphs_but_keeps_wrapped_lines_under_same_heading(self):
        from lessons.services.learning_object_builder import build_learning_objects

        heading = self.text("Components of OS", 50, label="section_header")
        lines = self.paragraph_fixture()
        merged = self.merge(*lines)
        blocks, _, _ = self.recover([heading, merged], extract=True)
        with redirect_stdout(StringIO()):
            drafts = build_learning_objects(blocks)

        self.assertEqual(len(drafts), 2)
        self.assertEqual([d["title"] for d in drafts], [heading.text, heading.text])
        self.assertEqual([d["content"] for d in drafts], [
            " ".join(line.text for line in lines[:2]),
            " ".join(line.text for line in lines[2:]),
        ])
        self.assertEqual([b["docling_label"] for b in blocks], ["section_header", "text", "text"])
        self.assertEqual([b["block_id"] for b in blocks], [0, 1, 2])
        self.assertEqual([b["document_order"] for b in blocks], [0, 1, 2])
        for block in blocks[1:]:
            self.assertEqual(block["paragraph_detection_method"], "source_paragraph_spacing")
            start, end = block["source_text_span"]
            self.assertEqual(block["original_text"], merged.text[start:end])
            self.assertEqual(block["source_docling_text"], merged.text)
        self.assertEqual(merged.text, " ".join(line.text for line in lines))

    def test_paragraph_recovery_does_not_depend_on_hyphens_or_terms(self):
        lines = self.paragraph_fixture(hyphens=False)
        blocks, _, _ = self.recover([self.merge(*lines)], extract=True)
        self.assertEqual(len(blocks), 2)
        self.assertTrue(all(b["docling_label"] == "text" for b in blocks))

    def test_paragraph_splits_keep_picture_order_and_active_heading(self):
        heading = self.text("Components of OS", 50, label="section_header")
        merged = self.merge(*self.paragraph_fixture())
        image = Mock()
        image.save.side_effect = lambda buffer, **kwargs: buffer.write(b"png")
        picture = Picture(
            get_image=Mock(return_value=image), captions=[], prov=provenance(1),
        )
        following = self.body(220)

        blocks, visuals, _ = self.recover([heading, merged, picture, following], extract=True)

        self.assertEqual([b["document_order"] for b in blocks], [0, 1, 2, 4])
        self.assertEqual(visuals[0]["document_order"], 3)
        self.assertEqual(visuals[0]["before_block_index"], 3)
        self.assertEqual(visuals[0]["section_title"], heading.text)

    def test_hyphens_without_paragraph_gaps_do_not_split_wrapped_text(self):
        merged = self.merge(*self.paragraph_fixture(spacing=(90, 108, 126, 144)))
        blocks, _, _ = self.recover([merged], extract=True)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["text"], merged.text)

    def test_uniform_double_spacing_does_not_split_each_line(self):
        merged = self.merge(*self.paragraph_fixture(spacing=(90, 126, 162, 198)))
        blocks, _, _ = self.recover([merged], extract=True)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["text"], merged.text)

    def test_page_break_alone_does_not_split_a_continuing_paragraph(self):
        lines = self.paragraph_fixture(spacing=(90, 108, 126, 144))
        merged = self.merge(*lines[:2])
        page = self.pdf.new_page(width=612, height=792)
        continuation = self.merge(
            self.text(lines[2].text, 90, page=page),
            self.text(lines[3].text, 108, page=page),
        )
        merged.text += " " + continuation.text
        merged.prov += continuation.prov
        blocks, _, _ = self.recover([merged], extract=True)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["pages"], [1, 2])
        self.assertEqual(blocks[0]["text"], merged.text)

    def test_uncertain_paragraph_text_alignment_is_left_unchanged(self):
        merged = self.merge(*self.paragraph_fixture())
        merged.text = merged.text.replace("Memory Manager", "An inconsistent OCR reading")
        blocks, _, _ = self.recover([merged], extract=True)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["text"], merged.text)

    def test_existing_list_item_is_not_split_on_paragraph_spacing(self):
        merged = self.merge(*self.paragraph_fixture())
        merged.label = "list_item"
        blocks, _, _ = self.recover([merged], extract=True)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["docling_label"], "list_item")

    def test_caption_and_table_text_are_not_split_into_paragraphs(self):
        merged = self.merge(*self.paragraph_fixture())
        caption_owner = SimpleNamespace(
            label="picture", prov=[], captions=[SimpleNamespace(cref=merged.self_ref)],
        )
        table = SimpleNamespace(label="table", prov=merged.prov)
        for owner in (caption_owner, table):
            with self.subTest(label=owner.label):
                blocks, _, _ = self.recover([merged, owner], extract=True)
                self.assertEqual(len(blocks), 1)
                self.assertEqual(blocks[0]["text"], merged.text)

    def test_merged_heading_and_body_are_separated_without_rewriting_text(self):
        heading = self.text("Advantages of Data Entering Devices", 90, underlined=True)
        body = self.text("1. Equipment and implementation cost is low", 120)
        merged = self.merge(heading, body)
        following = self.text("2. Easy to use", 150, label="list_item")

        blocks, _, _ = self.recover([merged, following], extract=True)

        self.assertEqual([b["docling_label"] for b in blocks], ["section_header", "text", "list_item"])
        self.assertEqual([b["text"] for b in blocks], [heading.text, body.text, following.text])
        self.assertEqual([b["document_order"] for b in blocks], [0, 1, 2])
        self.assertEqual([b["block_id"] for b in blocks], [0, 1, 2])
        for block in blocks[:2]:
            start, end = block["source_text_span"]
            self.assertEqual(block["original_text"], merged.text[start:end])
            self.assertEqual(block["source_docling_text"], merged.text)
            self.assertEqual(block["docling_ref"], merged.self_ref)
        self.assertEqual(merged.label, "text")
        self.assertEqual(merged.text, heading.text + " " + body.text)

    def test_multiple_merged_headings_switch_sections_for_subsequent_blocks(self):
        from lessons.services.learning_object_builder import build_learning_objects

        heading = self.text("Advantages of Data Entering Devices", 90, underlined=True)
        first = self.body(120)
        next_heading = self.text("Disadvantages of Data Entering Devices", 180, underlined=True)
        second = self.body(210)
        merged = self.merge(heading, first, next_heading, second)
        following = self.text("More details about the second section.", 240)

        blocks, _, _ = self.recover([merged, following], extract=True)
        with redirect_stdout(StringIO()):
            drafts = build_learning_objects(blocks)

        self.assertEqual([d["title"] for d in drafts], [heading.text, next_heading.text, next_heading.text])
        self.assertEqual([d["content"] for d in drafts], [first.text, second.text, following.text])

    def test_heading_at_end_of_merged_paragraph_switches_before_next_list(self):
        preceding = self.text("A preceding explanation of these devices.", 90)
        heading = self.text("Advantages of Data Entering Devices", 120, underlined=True)
        following = self.body(150, label="list_item")
        merged = self.merge(preceding, heading)

        blocks, _, _ = self.recover([merged, following], extract=True)

        self.assertEqual([b["docling_label"] for b in blocks], ["text", "section_header", "list_item"])
        self.assertEqual([b["text"] for b in blocks], [preceding.text, heading.text, following.text])

    def test_merged_text_with_uncertain_alignment_is_not_split(self):
        heading = self.text("Computer Families", 90, underlined=True)
        merged = self.merge(heading, self.body())
        merged.text = heading.text + " A different OCR reading of this content."
        self.assertEqual(self.recover([merged]), set())

    def test_multi_page_merged_text_keeps_new_heading_on_its_source_page(self):
        heading = self.text("First Section", 90, underlined=True)
        first = self.body(120)
        merged = self.merge(heading, first)
        page = self.pdf.new_page(width=612, height=792)
        next_heading = self.text("Second Section", 90, page=page, underlined=True)
        second = self.body(120, page=page)
        second_merged = self.merge(next_heading, second)
        merged.text += " " + second_merged.text
        merged.prov += second_merged.prov

        blocks, _, _ = self.recover([merged], extract=True)

        self.assertEqual([b["docling_label"] for b in blocks],
                         ["section_header", "text", "section_header", "text"])
        self.assertEqual(blocks[0]["pages"], [1])
        self.assertEqual(blocks[2]["pages"], [2])
        self.assertEqual(blocks[3]["pages"], [2])

    def test_merged_whitespace_offsets_preserve_original_source_slices(self):
        heading = self.text("Computer Families", 90, underlined=True)
        body = self.body()
        merged = self.merge(heading, body)
        merged.text = "  Computer\tFamilies\n\n" + body.text + "  "

        blocks, _, _ = self.recover([merged], extract=True)

        self.assertEqual([b["docling_label"] for b in blocks], ["section_header", "text"])
        self.assertEqual(blocks[0]["text"], "Computer\tFamilies")
        self.assertEqual(blocks[1]["text"], body.text)
        for block in blocks:
            start, end = block["source_text_span"]
            self.assertEqual(block["original_text"], merged.text[start:end])

    def test_inline_underlined_prefix_in_merged_text_is_not_split(self):
        import fitz

        prefix = self.text("Microcomputers", 90, underlined=True)
        continuation = self.text(
            "These are small devices.", 90,
            x=72 + fitz.get_text_length(prefix.text, fontsize=12) + 12,
        )
        merged = self.merge(prefix, continuation, self.body())
        self.assertEqual(self.recover([merged]), set())

    def test_recovers_standalone_heading_and_preserves_source_and_order(self):
        heading = self.text("Computer Families", 90, underlined=True)
        body = self.body(label="list_item")

        blocks, _, _ = self.recover([heading, body], extract=True)

        self.assertEqual(blocks[0]["docling_label"], "section_header")
        self.assertEqual(blocks[0]["original_docling_label"], "text")
        self.assertEqual(blocks[0]["heading_detection_method"], "standalone_underlined_layout")
        self.assertNotIn("heading_level", blocks[0])
        self.assertEqual([b["original_text"] for b in blocks], [heading.text, body.text])
        self.assertEqual([b["document_order"] for b in blocks], [0, 1])
        self.assertEqual([b["block_id"] for b in blocks], [0, 1])
        self.assertEqual(blocks[1]["docling_label"], "list_item")
        self.assertEqual(heading.label, "text")  # Do not mutate Docling's document.

    def test_keeps_existing_docling_heading_and_level(self):
        heading = self.text("Computer Families", 90, label="section_header", underlined=True)
        heading.level = 2

        blocks, _, _ = self.recover([heading, self.body()], extract=True)

        self.assertEqual(blocks[0]["docling_label"], "section_header")
        self.assertEqual(blocks[0]["heading_level"], 2)
        self.assertNotIn("heading_detection_method", blocks[0])

    def test_partial_underlining_is_not_enough(self):
        heading = self.text("Computer Families", 90, underlined=True, coverage=0.5)
        self.assertEqual(self.recover([heading, self.body()]), set())

    def test_ununderlined_standalone_line_is_unchanged(self):
        heading = self.text("Computer Families", 90)
        self.assertEqual(self.recover([heading, self.body()]), set())

    def test_blank_docling_items_do_not_hide_following_content(self):
        heading = self.text("Computer Families", 90, underlined=True)
        self.assertEqual(
            self.recover([heading, text_item("   ", 1), self.body()]),
            {heading.self_ref},
        )

    def test_inline_underlined_fragment_is_not_a_heading(self):
        import fitz

        heading = self.text("Microcomputers", 90, underlined=True)
        self.text(
            "These are small devices.", 90,
            x=72 + fitz.get_text_length(heading.text, fontsize=12) + 12,
        )
        self.assertEqual(self.recover([heading, self.body()]), set())

    def test_does_not_relabel_or_split_a_merged_paragraph(self):
        heading = self.text("Computer Families", 90, underlined=True)
        body = self.body()
        heading.text += " " + body.text
        tail = self.body(170)
        self.assertEqual(self.recover([heading, tail]), set())

    def test_existing_list_item_is_never_promoted(self):
        heading = self.text("Computer Families", 90, label="list_item", underlined=True)
        self.assertEqual(self.recover([heading, self.body()]), set())

    def test_requires_separation_from_preceding_content(self):
        previous = self.text("A preceding paragraph is close to the next line.", 72)
        heading = self.text("Computer Families", 90, underlined=True)
        self.assertEqual(self.recover([previous, heading, self.body()]), set())

    def test_requires_nearby_following_content(self):
        heading = self.text("Computer Families", 90, underlined=True)
        self.assertEqual(self.recover([heading, self.body(240)]), set())
        self.assertEqual(self.recover([heading]), set())

    def test_underlined_hyperlink_is_not_a_heading(self):
        import fitz

        heading = self.text("Computer Families", 90, underlined=True)
        self.page.insert_link({
            "kind": fitz.LINK_URI, "from": self.page.search_for(heading.text)[0],
            "uri": "https://example.com",
        })
        self.assertEqual(self.recover([heading, self.body()]), set())

    def test_caption_and_table_content_are_not_promoted(self):
        heading = self.text("Computer Families", 90, underlined=True)
        body = self.body()
        caption_owner = SimpleNamespace(
            label="picture", prov=[], captions=[SimpleNamespace(cref=heading.self_ref)],
        )
        table = SimpleNamespace(label="table", prov=heading.prov)
        for protected in (caption_owner, table):
            with self.subTest(label=protected.label):
                self.assertEqual(self.recover([heading, body, protected]), set())

    def test_repeated_running_header_is_not_promoted(self):
        first = self.text("Course Notes", 90, underlined=True)
        body = self.body()
        page = self.pdf.new_page(width=612, height=792)
        second = self.text("Course Notes", 90, page=page, underlined=True)
        second_body = self.body(page=page)
        self.assertEqual(self.recover([first, body, second, second_body]), set())

    def test_unavailable_native_layout_leaves_docling_output_unchanged(self):
        import fitz

        heading = self.text("Computer Families", 90, underlined=True)
        body = self.body()
        with patch("fitz.open", side_effect=fitz.FileDataError("Native layout unavailable")):
            with self.assertLogs("lessons.services.lesson_pdf_extractor", level="WARNING"):
                blocks, _, _ = LessonPdfExtractorTests().extract([heading, body])
        self.assertEqual([b["docling_label"] for b in blocks], ["text", "text"])
