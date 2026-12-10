import argparse
import json
import logging
import re
from pathlib import Path
from typing import List, Tuple

from papermage.magelib.box import Box
from papermage.magelib.entity import Entity
from papermage.magelib.names import ParagraphsFieldName, RowsFieldName, SentencesFieldName, TokensFieldName
from papermage.magelib.span import Span
from papermage.recipes import CoreRecipe

from src.papermage_compat import filter_noise_spans_from_papermage
from src.types import BoxModel, EquationEntity, PaperMageResult, ParagraphEntity, SectionEntity, SentenceEntity

logger = logging.getLogger("PAPERMAGE_PROCESSOR")


def compute_boxes_from_tokens(doc, entity) -> List[Box]:
    """Recover bounding boxes for an entity that has spans but no boxes.

    Some layers (notably `sentences`) are produced span-only by papermage, so
    they carry no boxes. We rebuild them by enclosing the boxes of the tokens
    the entity overlaps, grouping by page so we never construct a box that
    spans multiple pages (which `Box.create_enclosing_box` forbids).
    """
    boxes_by_page: dict[int, List[Box]] = {}
    for token in doc.intersect_by_span(entity, name=TokensFieldName):
        for box in token.boxes:
            boxes_by_page.setdefault(box.page, []).append(box)

    return [
        Box.create_enclosing_box(page_boxes)
        for _, page_boxes in sorted(boxes_by_page.items())
    ]


def entity_to_box_model(doc, entity) -> BoxModel | None:
    boxes = entity.boxes
    if len(boxes) == 0:
        boxes = compute_boxes_from_tokens(doc, entity)
    if len(boxes) == 0:
        return None
    box = boxes[0]
    return BoxModel(page=box.page, l=box.l, t=box.t, w=box.w, h=box.h)


# PaperMage's "paragraph" is a run of consecutive text rows that the layout model labels
# Paragraph, so two adjacent paragraphs in one block come back merged. We split such a run
# where a row ends a sentence but stops well short of the right margin (the last line of a
# paragraph), and the next row continues in the same column.
_SHORT_ROW_FRACTION = 0.9      # a row shorter than this share of its column's width is "short"
_SAME_COLUMN_LEFT_TOL = 0.1    # normalized page units; two-column pages put columns ~0.4 apart
_SENTENCE_END = re.compile(r"[.?!:][)\]\"']*$")


def _looks_like_prose_end(text: str) -> bool:
    """Ends a sentence and has real words (not spaced-out letters from table headers)."""
    text = text.strip()
    return bool(_SENTENCE_END.search(text)) and sum(len(w) >= 3 for w in text.split()) >= 2


def split_paragraph_rows(rows: list[tuple[int, float, float, str]]) -> list[list[int]]:
    """
    Group a paragraph's rows into the paragraphs they really are.
    ``rows`` are (page, left, right, text) in reading order; returns lists of row indexes.
    """
    groups: list[list[int]] = [[0]]
    for i in range(1, len(rows)):
        page, left, right, text = rows[i - 1]
        next_page, next_left, _, _ = rows[i]
        same_column = next_page == page and abs(next_left - left) <= _SAME_COLUMN_LEFT_TOL
        column = [r for r in rows if r[0] == page and abs(r[1] - left) <= _SAME_COLUMN_LEFT_TOL]
        column_left = min(r[1] for r in column)
        column_width = max(r[2] for r in column) - column_left
        is_short = (right - column_left) < _SHORT_ROW_FRACTION * column_width
        if same_column and is_short and _looks_like_prose_end(text):
            groups.append([i])
        else:
            groups[-1].append(i)
    return groups


def _paragraph_pieces(doc, para) -> list[tuple[list[Span], str, BoxModel | None]]:
    """(spans, text, box) for each real paragraph inside one PaperMage paragraph entity."""
    rows = list(doc.intersect_by_span(para, name=RowsFieldName))
    row_info = [(r.boxes[0].page, r.boxes[0].l, r.boxes[0].l + r.boxes[0].w, r.text) for r in rows if r.boxes]
    groups = split_paragraph_rows(row_info) if len(row_info) == len(rows) and len(rows) > 1 else [[]]
    if len(groups) == 1:
        return [(para.spans, para.text.strip(), entity_to_box_model(doc, para))]

    pieces = []
    for group in groups:
        group_rows = [rows[i] for i in group]
        start = min(sp.start for r in group_rows for sp in r.spans)
        end = max(sp.end for r in group_rows for sp in r.spans)
        first_page = group_rows[0].boxes[0].page
        enclosing = Box.create_enclosing_box(
            [b for r in group_rows for b in r.boxes if b.page == first_page])
        pieces.append((
            [Span(start, end)],
            doc.symbols[start:end].strip(),
            BoxModel(page=enclosing.page, l=enclosing.l, t=enclosing.t, w=enclosing.w, h=enclosing.h),
        ))
    return pieces


def _span_overlap(a: list[Span], b: list[Span]) -> int:
    """Number of characters two span lists have in common."""
    return sum(max(0, min(x.end, y.end) - max(x.start, y.start)) for x in a for y in b)


def get_section_sentences_and_paragraphs(
    doc, body_start: int, body_end: int
) -> Tuple[List[SentenceEntity], List[ParagraphEntity]]:
    """Collect sentences and paragraphs whose spans fall within a section body."""
    if body_start >= body_end:
        return [], []

    body = Entity(spans=[Span(body_start, body_end)])

    sentences: List[SentenceEntity] = []
    sentence_spans: dict[str, list[Span]] = {}
    for sent in doc.intersect_by_span(body, name=SentencesFieldName):
        box_model = entity_to_box_model(doc, sent)
        if box_model is None:
            logger.warning("No box found for sentence %s", sent.text[:80])
            continue
        sentences.append(
            SentenceEntity(
                entity_id=f"sen_{sent.id}",
                sentence_content=sent.text.strip(),
                page_index=box_model.page,
                box=box_model,
            )
        )
        sentence_spans[f"sen_{sent.id}"] = sent.spans

    paragraphs: List[ParagraphEntity] = []
    paragraph_spans: dict[str, list[Span]] = {}
    for para in doc.intersect_by_span(body, name=ParagraphsFieldName):
        pieces = _paragraph_pieces(doc, para)
        for k, (spans, text, box_model) in enumerate(pieces):
            if box_model is None:
                logger.warning("No box found for paragraph %s", text[:80])
                continue
            entity_id = f"prg_{para.id}" if len(pieces) == 1 else f"prg_{para.id}_{k}"
            paragraphs.append(
                ParagraphEntity(
                    entity_id=entity_id,
                    paragraph_content=text,
                    page_index=box_model.page,
                    box=box_model,
                )
            )
            paragraph_spans[entity_id] = spans

    # Each sentence belongs to the paragraph it overlaps most (by text span), if any.
    by_id = {p.entity_id: p for p in paragraphs}
    for sentence in sentences:
        overlaps = {
            pid: _span_overlap(sentence_spans[sentence.entity_id], spans)
            for pid, spans in paragraph_spans.items()
            if pid in by_id
        }
        best = max(overlaps, key=overlaps.get, default=None)
        if best is not None and overlaps[best] > 0:
            by_id[best].sentence_ids.append(sentence.entity_id)

    return sentences, paragraphs


def _paper_title(doc) -> str:
    """PDF metadata title, else the first block PaperMage labels "Title", else "Untitled"."""
    if doc.metadata.title:
        return doc.metadata.title
    for title in doc.titles:
        text = " ".join(title.text.split())
        if text:
            return text
    return "Untitled"


def papermage_process(file_input: Path | bytes) -> PaperMageResult:
    recipe = CoreRecipe()
    doc = recipe.run(file_input, filetype="pdf")

    n_pages = len(doc.pages)

    result_payload = PaperMageResult(
        paper_title=_paper_title(doc),
        n_pages=n_pages,
        equations=[],
        sections=[],
    )

    sections = sorted(doc.sections, key=lambda s: s.start)
    skip_first_section = False
    abstract_body_start = 0
    abstract_body_end = 0

    if len(doc.abstracts) == 0:
        logger.warning("No abstract found directly, looking at the first section...")
        first_section = sections[0]
        if "abstract" in first_section.text.lower().replace(" ", ""):
            skip_first_section = True
            abstract_body_start = first_section.end
            abstract_body_end = (
                sections[1].start if len(sections) > 1 else len(doc.symbols)
            )
            abstract_content = doc.symbols[abstract_body_start:abstract_body_end].strip()
            abstract_box = entity_to_box_model(doc, first_section)
            if abstract_box is None:
                abstract_box = BoxModel(page=0, l=0, t=0, w=0, h=0)
        else:
            logger.warning("No abstract found!")
            abstract_content = "abstract not found"
            abstract_box = BoxModel(page=0, l=0, t=0, w=0, h=0)
    else:
        abstract = doc.abstracts[0]
        abstract_content = abstract.text
        abstract_body_start = abstract.start
        abstract_body_end = abstract.end
        abstract_box = entity_to_box_model(doc, abstract)
        if abstract_box is None:
            abstract_box = BoxModel(page=0, l=0, t=0, w=0, h=0)

    abstract_sentences, abstract_paragraphs = get_section_sentences_and_paragraphs(
        doc, abstract_body_start, abstract_body_end
    )
    result_payload.sections.append(
        SectionEntity(
            entity_id="abstract",
            section_header="abstract",
            section_content=abstract_content,
            page_index=abstract_box.page,
            box=abstract_box,
            paragraphs=abstract_paragraphs,
            sentences=abstract_sentences,
        )
    )

    for equation in sorted(doc.equations, key=lambda e: e.start):
        box_model = entity_to_box_model(doc, equation)
        if box_model is None:
            logger.warning("No box found for equation %s", equation.text[:80])
            continue
        result_payload.equations.append(
            EquationEntity(
                entity_id=f"eq_{equation.id}",
                equation_content=equation.text.strip(),
                page_index=box_model.page,
                box=box_model,
            )
        )

    for i, section in enumerate(sections):
        if skip_first_section and i == 0:
            continue

        body_start = section.end
        body_end = sections[i + 1].start if i + 1 < len(sections) else len(doc.symbols)

        box_model = entity_to_box_model(doc, section)
        if box_model is None:
            logger.warning("No box found for section %s", section.text[:80])
            continue

        sentences, paragraphs = get_section_sentences_and_paragraphs(doc, body_start, body_end)
        result_payload.sections.append(
            SectionEntity(
                entity_id=f"sec_{section.id}",
                section_header=section.text,
                section_content=doc.symbols[body_start:body_end].strip(),
                page_index=box_model.page,
                box=box_model,
                paragraphs=paragraphs,
                sentences=sentences,
            )
        )

    return filter_noise_spans_from_papermage(result_payload)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", help="Input PDF path")
    parser.add_argument("--output", help="Output JSON path")

    args = parser.parse_args()

    with open(args.pdf, "rb") as f:
        result = papermage_process(f)

    with open(args.output, "w") as f:
        json.dump(result.model_dump(), f)
