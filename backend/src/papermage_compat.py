import re

from src.types import ContentEntity, PaperMageResult

_EXCLUDE_HEADERS = re.compile(
    r"^(Introduction|Discussion|Acknowledgements?|References?|Conclusion|Related Work)s?$",
    re.IGNORECASE,
)


def is_noise_span_text(text: str) -> bool:
    """Drop chart ticks, table fragments, and other non-prose spans from PaperMage."""
    stripped = re.sub(r"\s+", " ", (text or "").strip())
    if not stripped or len(stripped) <= 3:
        return True

    alpha = [c for c in stripped if c.isalpha()]
    digits = sum(c.isdigit() for c in stripped)
    tokens = stripped.replace(".", "").split()

    if re.fullmatch(r"[\d\s.,+\-−%:;>]+", stripped):
        return True
    if len(stripped) <= 20 and digits > 0 and len(alpha) <= 3:
        return True
    if len(tokens) >= 3 and all(len(t) <= 2 for t in tokens):
        return True
    if len(stripped) <= 8 and stripped.endswith(".") and len(tokens) <= 2 and len(alpha) <= 3:
        return True
    if len(stripped) <= 40 and re.search(r"\s0\s*\.$", stripped) and digits >= 2:
        return True
    single_alpha = sum(1 for t in tokens if len(t) == 1 and t.isalpha())
    if len(stripped) <= 30 and single_alpha >= 3:
        return True
    return False


def filter_noise_spans_from_papermage(papermage: PaperMageResult) -> PaperMageResult:
    """Remove noisy sentences/paragraphs from each section, in place."""
    for section in papermage.sections:
        section.sentences = [
            s for s in section.sentences if not is_noise_span_text(s.sentence_content)
        ]
        section.paragraphs = [
            p for p in section.paragraphs if not is_noise_span_text(p.paragraph_content)
        ]
    return papermage


def hydrate_entity_contents(
    entities: list[ContentEntity],
    papermage: PaperMageResult,
) -> list[ContentEntity]:
    """Fill in ``content`` (and a paragraph's or sentence's parent ``section_id``) on stage-1 entities, which carry only ids."""
    sections = papermage.sections

    for entity in entities:
        entity_id = entity.entity_id

        if entity.content_type == "equation":
            equation = next((eq for eq in papermage.equations if eq.entity_id == entity_id), None)
            if equation is None:
                raise ValueError(f"Could not find equation {entity_id} in canonical papermage.")
            entity.content = equation.equation_content

        elif entity.content_type == "section":
            section = next(
                (sec for sec in sections if sec.entity_id in (entity_id, entity.section_id)),
                None,
            )
            if section is None:
                raise ValueError(f"Could not find section for {entity_id} in canonical papermage.")
            entity.content = section.section_content

        else:  # paragraph or sentence: look in the stated parent section first, then in every section
            is_paragraph = entity.content_type == "paragraph"
            parent = next((sec for sec in sections if sec.entity_id == entity.section_id), None)
            search_order = ([parent] if parent is not None else []) + sections
            section, found = next(
                (
                    (sec, item)
                    for sec in search_order
                    for item in (sec.paragraphs if is_paragraph else sec.sentences)
                    if item.entity_id == entity_id
                ),
                (None, None),
            )
            if found is None:
                raise ValueError(f"Could not find {entity.content_type} {entity_id} in canonical papermage.")
            entity.content = found.paragraph_content if is_paragraph else found.sentence_content
            if not entity.section_id:
                entity.section_id = section.entity_id

    return entities


def prepare_papermage_result_for_llm(papermage: PaperMageResult) -> dict:
    """
    The view of a PaperMage result that the key-section LLM reads, as a plain dict for
    writing to JSON. Text appears only on sentences, nested section > paragraph > sentence;
    sentences that lie in no paragraph (or every sentence, for results without paragraph
    links) stay directly under the section. Boxes and section_content are dropped, sections
    like Introduction/References are skipped, and each section header is removed from its
    sentences.
    """
    view = papermage.model_dump(exclude={
        "equations": {"__all__": {"box": True}},
        "sections": True,
    })
    kept = []
    for section in papermage.sections:
        header = section.section_header.strip()
        if _EXCLUDE_HEADERS.match(header):
            continue
        loose = {
            sentence.entity_id: {
                "entity_id": sentence.entity_id,
                "sentence_content": sentence.sentence_content.replace(header, ""),
                "page_index": sentence.page_index,
            }
            for sentence in section.sentences
        }
        paragraphs = []
        for paragraph in section.paragraphs:
            inside = [loose.pop(sid) for sid in paragraph.sentence_ids if sid in loose]
            if inside:
                paragraphs.append({
                    "entity_id": paragraph.entity_id,
                    "page_index": paragraph.page_index,
                    "sentences": inside,
                })
        kept.append({
            "entity_id": section.entity_id,
            "section_header": section.section_header,
            "page_index": section.page_index,
            "paragraphs": paragraphs,
            "sentences": list(loose.values()),
        })
    view["sections"] = kept
    return view
