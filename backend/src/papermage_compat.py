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
    """Fill in ``content`` (and a sentence's parent ``section_id``) on stage-1 entities, which carry only ids."""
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

        else:  # sentence: look in the stated parent section first, then in every section
            parent = next((sec for sec in sections if sec.entity_id == entity.section_id), None)
            search_order = ([parent] if parent is not None else []) + sections
            section, sentence = next(
                (
                    (sec, sent)
                    for sec in search_order
                    for sent in sec.sentences
                    if sent.entity_id == entity_id
                ),
                (None, None),
            )
            if sentence is None:
                raise ValueError(f"Could not find sentence {entity_id} in canonical papermage.")
            entity.content = sentence.sentence_content
            if not entity.section_id:
                entity.section_id = section.entity_id

    return entities


def prepare_papermage_result_for_llm(papermage: PaperMageResult) -> dict:
    """
    The view of a PaperMage result that the key-section LLM reads, as a plain dict
    for writing to JSON: boxes, section_content and paragraphs are dropped, sections
    like Introduction/References are skipped, and each section header is removed
    from its sentences.
    """
    view = papermage.model_dump(exclude={
        "equations": {"__all__": {"box": True}},
        "sections": {"__all__": {
            "box": True,
            "section_content": True,
            "paragraphs": True,
            "sentences": {"__all__": {"box": True}},
        }},
    })
    kept = []
    for section in view["sections"]:
        header = section["section_header"].strip()
        if _EXCLUDE_HEADERS.match(header):
            continue
        for sentence in section["sentences"]:
            sentence["sentence_content"] = sentence["sentence_content"].replace(header, "")
        kept.append(section)
    view["sections"] = kept
    return view
