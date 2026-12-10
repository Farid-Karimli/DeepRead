import pytest

from src.agentic_localization.resolver import Resolver
from src.agentic_localization.schema import (
    BlockRecord,
    ClassRecord,
    FileRecord,
    PlannerOutput,
    RepoMap,
    ResolverOutput,
    ResolverSymbol,
    SymbolRecord,
    SymbolTableEntry,
)
from src.agentic_localization.utils import parse_llm_output


def test_parse_llm_output_accepts_fenced_json():
    raw = '```json\n{"reasoning": "r", "verdict": "likely", "candidates": [{"filepath": "a.py", "anchor_symbol": "A.f"}]}\n```'
    out = parse_llm_output(raw, PlannerOutput, "test")
    assert out.verdict == "likely"
    assert out.candidates[0].anchor_symbol == "A.f"
    assert out.candidates[0].confidence == ""


def test_parse_llm_output_rejects_text_that_is_not_json():
    with pytest.raises(ValueError, match="no parseable JSON"):
        parse_llm_output("I could not find it.", PlannerOutput, "test")


def test_parse_llm_output_rejects_wrong_shape():
    with pytest.raises(ValueError):
        parse_llm_output('{"symbols": [{"name": "A.f"}]}', ResolverOutput, "test")
    with pytest.raises(ValueError):
        parse_llm_output('{"candidates": "none"}', PlannerOutput, "test")


def test_resolve_spans_reads_menu_entries_and_whole_symbol(tmp_path):
    (tmp_path / "m.py").write_text("\n".join(f"line{i}" for i in range(1, 11)))
    method = SymbolRecord(
        name="f", qualified_name="A.f", node_type="function_definition",
        start_line=3, end_line=9,
        blocks=[BlockRecord(label="first", start_line=4, end_line=5)],
    )
    repo_map = RepoMap(
        repo_url="u", commit_sha="c", language="python",
        files=[FileRecord(filepath="m.py", language="python", classes=[
            ClassRecord(name="A", qualified_name="A", start_line=1, end_line=10, methods=[method])
        ])],
        symbols={"A.f": [SymbolTableEntry(
            qualified_name="A.f", filepath="m.py", node_type="function_definition",
            start_line=3, end_line=9)]},
    )
    resolver = Resolver.__new__(Resolver)  # skip building the API client
    snippets = resolver.resolve_spans(
        [ResolverSymbol(filepath="m.py", name="A.f", spans=[0, -1]),
         ResolverSymbol(filepath="m.py", name="missing", spans=[0])],
        repo_map=repo_map, repo_root=tmp_path,
    )
    assert [(s.start_line, s.end_line) for s in snippets] == [(4, 5), (3, 9)]
    assert snippets[0].content == "line4\nline5"
