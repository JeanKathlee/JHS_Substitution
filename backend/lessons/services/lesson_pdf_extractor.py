"""Extract Docling text, pictures and structured tables from lesson PDFs."""
from pprint import pprint
import logging
import warnings
from io import BytesIO


logger = logging.getLogger(__name__)


class LessonExtractionPending(RuntimeError):
    """A caller tried to use the retired line-based PDF extractor."""


def join_text_lines(_text_lines):
    """Deprecated compatibility stub; Docling already supplies text blocks."""
    warnings.warn(
        "join_text_lines() is retired; use extract_lesson_pdf_blocks() instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    raise LessonExtractionPending(
        "Line-based extraction has been retired. "
        "Use extract_lesson_pdf_blocks()."
    )


def _page_metadata(item):
    pages = list(dict.fromkeys(prov.page_no for prov in item.prov))

    return {
        "page": pages[0] if pages else 1,
        "pages": pages,
    }
def _list_metadata(item, document):
    """Preserve source list markers and nested-list ancestry."""
    from docling_core.types.doc import ListGroup, ListItem

    if not isinstance(item, ListItem):
        return {}

    list_path = []
    parent = item.parent

    while parent is not None:
        node = parent.resolve(document)
        if isinstance(node, ListGroup):
            list_path.append(node.self_ref)
        parent = node.parent

    list_path.reverse()

    return {
        "list_marker": item.marker,
        "list_enumerated": item.enumerated,
        "list_path": list_path,
        "list_depth": max(0, len(list_path) - 1),
    }


def _recover_layout_boundaries(pdf_path, items):
    """Locate missed headings and clear paragraph gaps in native PDF text."""
    text_items = [
        item for item, _ in items if (getattr(item, "text", None) or "").strip()
    ]
    candidates = [
        (item, text_items[index + 1] if index + 1 < len(text_items) else None)
        for index, item in enumerate(text_items)
        if str(item.label) == "text"
        and item.prov
        and all(getattr(prov, "bbox", None) is not None for prov in item.prov)
    ]
    if not candidates:
        return {}, {}

    import fitz

    caption_refs = {
        ref.cref for item, _ in items
        for ref in (getattr(item, "captions", None) or [])
    }
    protected = [
        prov for item, _ in items
        if str(getattr(item, "label", "")) in {
            "table", "picture", "code", "form", "document_index", "key_value_region",
        }
        for prov in item.prov if getattr(prov, "bbox", None) is not None
    ]
    recovered = {}
    paragraph_breaks = {}
    try:
        with fitz.open(pdf_path) as pdf:
            pages = {}
            edge_pages = {}
            for number, page in enumerate(pdf, start=1):
                lines = [
                    (" ".join("".join(s["text"] for s in line["spans"]).split()),
                     fitz.Rect(line["bbox"]))
                    for block in page.get_text("dict", sort=True)["blocks"]
                    for line in block.get("lines", [])
                    if any(s["text"].strip() for s in line["spans"])
                ]
                for text, box in lines:
                    if box.y0 < page.rect.height * 0.10 or box.y1 > page.rect.height * 0.90:
                        edge_pages.setdefault(text, set()).add(number)
                rules = [
                    drawing["rect"] for drawing in page.get_drawings()
                    if drawing["rect"].height <= 2 and drawing["rect"].width >= 10
                ]
                pages[number] = (page.rect.height, lines, rules, page.get_links())

            def source_box(prov):
                box = prov.bbox.to_top_left_origin(pages[prov.page_no][0])
                return fitz.Rect(box.l, box.t, box.r, box.b)

            for item, following in candidates:
                if item.self_ref in caption_refs:
                    continue
                # Map collapsed whitespace back to exact original character offsets.
                positions = [i for i, char in enumerate(item.text)
                             if not char.isspace() or (i and not item.text[i - 1].isspace())]
                normalized = "".join(" " if item.text[i].isspace() else item.text[i]
                                     for i in positions)
                source_lines = []
                for prov in item.prov:
                    if prov.page_no not in pages:
                        continue
                    region = source_box(prov)
                    source_lines.extend(
                        (prov.page_no, index, value, box)
                        for index, (value, box) in enumerate(pages[prov.page_no][1])
                        if region.contains((box.tl + box.br) / 2)
                    )
                breaks = _source_paragraph_breaks(
                    source_lines, pages, normalized, positions, protected, source_box,
                )
                if breaks:
                    paragraph_breaks[item.self_ref] = breaks
                spans = []
                for page_no, index, text, box in source_lines:
                    if not text or len(text) > 140 or normalized.count(text) != 1:
                        continue
                    start = normalized.find(text)
                    end = start + len(text)
                    if (start and normalized[start - 1] != " ") or (
                        end < len(normalized) and normalized[end] != " "
                    ):
                        continue
                    _, lines, rules, links = pages[page_no]
                    if index + 1 >= len(lines):
                        continue
                    body_text, body = lines[index + 1]
                    # The body must belong to this item or the next Docling item.
                    body_inside = any(
                        p.page_no == page_no and source_box(p).contains((body.tl + body.br) / 2)
                        for p in item.prov
                    )
                    if body_inside:
                        if not normalized[end:].lstrip().startswith(body_text):
                            continue
                    elif (
                        normalized[end:].strip()
                        or following is None
                        or str(following.label) not in {"text", "list_item"}
                        or following.self_ref in caption_refs
                        or not any(
                            p.page_no == page_no
                            and getattr(p, "bbox", None) is not None
                            and source_box(p).contains((body.tl + body.br) / 2)
                            for p in following.prov
                        )
                    ):
                        continue
                    if len(body_text.split()) < 4 and (
                        body_inside or str(following.label) != "list_item"
                    ):
                        continue
                    if not _is_standalone_underlined_line(
                        text, box, body, lines, rules, links, page_no,
                        edge_pages, protected, source_box,
                    ):
                        continue
                    spans.append((positions[start], positions[end - 1] + 1, page_no))
                if spans:
                    spans = sorted(set(spans))
                    if [page for _, _, page in spans] == sorted(page for _, _, page in spans):
                        recovered[item.self_ref] = spans
    except (fitz.FileDataError, OSError, RuntimeError, ValueError) as exc:
        logger.warning("Layout fallback skipped: native PDF layout unavailable: %s", exc)
        return {}, {}
    return recovered, paragraph_breaks


def _source_paragraph_breaks(source_lines, pages, normalized, positions, protected, source_box):
    """Require extra spacing, aligned lines and an exact local text match."""
    from statistics import median

    def compatible(previous, current):
        return (
            previous.height > 0 and current.height > 0
            and abs(previous.x0 - current.x0) <= min(previous.height, current.height) * 0.5
            and 0.8 <= previous.height / current.height <= 1.25
        )

    normal_gaps = {}
    for page_no in {line[0] for line in source_lines}:
        lines = pages[page_no][1]
        gaps = [
            current.y0 - previous.y1
            for (_, previous), (_, current) in zip(lines, lines[1:])
            if compatible(previous, current)
            and 0 <= current.y0 - previous.y1 <= min(previous.height, current.height) * 0.75
        ]
        if gaps:
            normal_gaps[page_no] = median(gaps)

    breaks = []
    for previous, current in zip(source_lines, source_lines[1:]):
        page_no, index, text, box = current
        prev_page, prev_index, prev_text, prev_box = previous
        if (
            prev_page != page_no or index != prev_index + 1
            or page_no not in normal_gaps or not compatible(prev_box, box)
        ):
            continue
        # Uniformly double-spaced text must not become one object per line.
        gap = box.y0 - prev_box.y1
        if gap < max(min(prev_box.height, box.height) * 0.75, normal_gaps[page_no] * 1.8):
            continue
        if any(
            prov.page_no == page_no and (
                source_box(prov).contains((box.tl + box.br) / 2)
                or source_box(prov).contains((prev_box.tl + prev_box.br) / 2)
            )
            for prov in protected
        ):
            continue
        # Match both adjacent lines, not a keyword, dash, or repeated phrase.
        context = prev_text + " " + text
        if normalized.count(context) != 1:
            continue
        start = normalized.find(context)
        stop = start + len(context)
        if (start and normalized[start - 1] != " ") or (
            stop < len(normalized) and normalized[stop] != " "
        ):
            continue
        breaks.append((positions[start + len(prev_text) + 1], page_no))
    # A reordered or ambiguous multi-page block should be left intact.
    breaks = sorted(set(breaks))
    if [page for _, page in breaks] != sorted(page for _, page in breaks):
        return []
    return breaks


def _is_standalone_underlined_line(
    text, box, body, lines, rules, links, page_no, edge_pages, protected, source_box,
):
    import fitz

    height = box.height
    if height <= 0 or box.width <= 0 or len(edge_pages.get(text, set())) > 1:
        return False
    # Reject inline fragments, links, and text inside structured objects.
    if any(
        other != box
        and abs((other.y0 + other.y1 - box.y0 - box.y1) / 2) < height * 0.4
        for _, other in lines
    ):
        return False
    if any(fitz.Rect(link["from"]).intersects(box) for link in links):
        return False
    if any(
        prov.page_no == page_no
        and source_box(prov).contains((box.tl + box.br) / 2)
        for prov in protected
    ):
        return False
    underlined = any(
        box.y0 + height * 0.60 <= (rule.y0 + rule.y1) / 2 <= box.y1 + 2
        and max(0, min(box.x1, rule.x1) - max(box.x0, rule.x0)) >= box.width * 0.90
        and rule.width <= box.width * 1.15
        for rule in rules
    )
    previous_bottom = max(
        (other.y1 for _, other in lines
         if other.y1 <= box.y0 and other.x0 < box.x1 and other.x1 > box.x0),
        default=0,
    )
    return (
        underlined
        and box.y0 - previous_bottom >= height * 0.5
        and height * 0.35 <= body.y0 - box.y1 <= height * 3
        and box.x0 - height * 0.5 <= body.x0 <= box.x0 + height * 4
    )


def _layout_parts(items, recovered_spans, paragraph_breaks):
    """Separate verified boundaries while retaining source text and references."""
    from copy import copy

    for item, _ in items:
        spans = recovered_spans.get(getattr(item, "self_ref", ""), [])
        breaks = paragraph_breaks.get(getattr(item, "self_ref", ""), [])
        if not spans and not breaks:
            yield item, {}
            continue
        # Paragraph gaps inside a recovered heading must not break that heading.
        breaks = [(offset, page) for offset, page in breaks
                  if not any(start < offset < end for start, end, _ in spans)]
        cuts = sorted({0, len(item.text), *(offset for span in spans for offset in span[:2]),
                       *(offset for offset, _ in breaks)})
        heading_pages = {(start, end): page for start, end, page in spans}
        page_anchors = [(start, page) for start, _, page in spans] + breaks
        for start, end in zip(cuts, cuts[1:]):
            if not item.text[start:end].strip():
                continue
            part = copy(item)
            part.text = item.text[start:end]
            metadata = {}
            if (start, end) in heading_pages:
                part.label = "section_header"
                part.prov = [p for p in item.prov if p.page_no == heading_pages[start, end]]
                metadata.update(
                    original_docling_label=str(item.label),
                    heading_detection_method="standalone_underlined_layout",
                )
            if len(cuts) > 2:
                metadata.update(source_docling_text=item.text, source_text_span=[start, end])
                if (start, end) not in heading_pages:
                    first_page = max((page for offset, page in page_anchors if offset <= start),
                                     default=min(p.page_no for p in item.prov))
                    last_page = min((page for offset, page in page_anchors if offset >= end),
                                    default=max(p.page_no for p in item.prov))
                    part.prov = [p for p in item.prov if first_page <= p.page_no <= last_page]
                    if breaks:
                        metadata["paragraph_detection_method"] = "source_paragraph_spacing"
            yield part, metadata


#1
def extract_lesson_pdf_blocks(pdf_path):
    """Return (blocks, visuals, tables) with Docling document-order markers."""
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        HeadingHierarchyOptions,
        LayoutObjectDetectionOptions,
        PdfPipelineOptions,
    )
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling_core.types.doc import PictureItem, TableItem

    options = PdfPipelineOptions(
        generate_picture_images=True, #crop
        generate_page_images=True,  #rendering
        do_table_structure=True,
        do_ocr=True,
    )
    options.layout_options = LayoutObjectDetectionOptions.from_preset(
        "layout_egret_xlarge"
    )
    options.heading_hierarchy_options = HeadingHierarchyOptions(enabled=True)

    converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_options=options,
            )
        }
    )

    document = converter.convert(str(pdf_path)).document
    items = list(document.iterate_items())
    recovered_spans, paragraph_breaks = _recover_layout_boundaries(pdf_path, items)

    blocks = []
    tables = []
    visuals = []
    active_heading = ""
    active_heading_ref = ""

    parts = _layout_parts(items, recovered_spans, paragraph_breaks)
    for document_order, (item, recovery_metadata) in enumerate(parts):
        if isinstance(item, PictureItem):
            image = item.get_image(document)

            if image is None:
                continue

            buffer = BytesIO()
            image.save(buffer, format="PNG")

            caption = "\n".join(
                ref.resolve(document).text.strip()
                for ref in item.captions
            )

            visuals.append({
                **_page_metadata(item),
                "block_index": f"picture_{len(visuals)}",
                "before_block_index": len(blocks),
                "png_bytes": buffer.getvalue(),
                "caption": caption,
                "caption_refs": [
                    ref.cref for ref in item.captions
                ],
                "section_title": active_heading,
                "heading_ref": active_heading_ref,
                "document_order": document_order,
            })
            continue

        if isinstance(item, TableItem):
            caption = "\n".join(
                ref.resolve(document).text.strip()
                for ref in item.captions
            )

            image = item.get_image(document)
            png_bytes = b""

            if image is not None:
                buffer = BytesIO()
                image.save(buffer, format="PNG")
                png_bytes = buffer.getvalue()

            tables.append({
                "table_id": len(tables),
                "caption": caption,
                "caption_refs": [
                    ref.cref for ref in item.captions
                ],
                "section_title": active_heading,
                "heading_ref": active_heading_ref,
                **_page_metadata(item),
                "before_block_index": len(blocks),
                "data": item.data.model_dump(mode="json"),
                "png_bytes": png_bytes,
                "document_order": document_order,
            })
            continue

        text = getattr(item, "text", None)

        if not text or not text.strip():
            continue

        cleaned_text = text.strip()

        if cleaned_text.startswith("\uf06c"):
            cleaned_text = cleaned_text[1:].lstrip()

        if not cleaned_text:
            continue

        label = str(item.label)
        heading_metadata = dict(recovery_metadata)

        if label in {"title", "section_header", "heading"}:
            active_heading = cleaned_text
            active_heading_ref = item.self_ref
            if not recovery_metadata and getattr(item, "level", None) is not None:
                heading_metadata["heading_level"] = item.level

        blocks.append({
            "block_id": len(blocks),
            "block_index": len(blocks),
            **_page_metadata(item),
            "original_text": text,
            "text": cleaned_text,
            "docling_label": label,
            **heading_metadata,
            **_list_metadata(item, document),
            "docling_ref": item.self_ref,
            "document_order": document_order,
        })

    logger.debug(
        "Docling extracted %d text blocks, %d pictures and %d tables.",
        len(blocks),
        len(visuals),
        len(tables),
    )

    return blocks, visuals, tables


def preview_docling_pdf(pdf_path):
    import json
    from pathlib import Path

    blocks, visuals, tables = extract_lesson_pdf_blocks(pdf_path)

    def encode_binary(value):
        if isinstance(value, (bytes, bytearray)):
            return f"<PNG: {len(value)} bytes>"
        raise TypeError(f"Cannot serialize {type(value).__name__}")

    output = json.dumps(
        {"blocks": blocks, "visuals": visuals, "tables": tables},
        indent=2,
        ensure_ascii=False,
        default=encode_binary,
    )

    path = Path("lesson_extraction_debug.json").resolve()
    path.write_text(output, encoding="utf-8")
    # print(f"Saved: {path}")
    # print(f"Blocks: {len(blocks)}, visuals: {len(visuals)}, tables: {len(tables)}")
