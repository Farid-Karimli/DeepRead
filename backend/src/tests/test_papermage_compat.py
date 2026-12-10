from pathlib import Path

import pytest

from src.agent import _match_from_localization
from src.agent_utils import (
    _rank_github_urls,
    code_matches_schema,
    hydrate_code_snippet_filepaths,
    is_placeholder_github_url,
    to_repo_relative_filepath,
)
from src.papermage_compat import (
    filter_noise_spans_from_papermage,
    hydrate_entity_contents,
    is_noise_span_text,
    prepare_papermage_result_for_llm,
)
from src.types import (
    ContentEntity,
    ContentToCodeResult,
    KeyEntitiesResult,
    KeySectionsCodeResult,
    PaperMageResult,
)



def test_is_noise_span_text():
    assert is_noise_span_text("05 0.")
    assert is_noise_span_text("ac.")
    assert is_noise_span_text("0 0 .")
    assert is_noise_span_text("40 Offline BC 0.")
    assert not is_noise_span_text(
        "However, their generalization ability remains unclear due to evaluations."
    )
    assert not is_noise_span_text("PMLR 235, 2024.")


def test_filter_noise_spans_from_papermage():
    papermage = PaperMageResult.model_validate({
        "paper_title": "T",
        "n_pages": 1,
        "equations": [],
        "sections": [
            {
                "entity_id": "sec_0",
                "section_header": "Method",
                "section_content": "body",
                "page_index": 0,
                "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                "sentences": [
                    {"entity_id": "sen_0", "sentence_content": "10 0.", "page_index": 0,
                     "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1}},
                    {"entity_id": "sen_1", "sentence_content": "We train a ResNet encoder.",
                     "page_index": 0, "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1}},
                ],
                "paragraphs": [],
            }
        ],
    })
    filtered = filter_noise_spans_from_papermage(papermage)
    assert len(filtered.sections[0].sentences) == 1
    assert filtered.sections[0].sentences[0].entity_id == "sen_1"


def test_prepare_papermage_result_for_llm_skips_excluded_sections():
    papermage = PaperMageResult.model_validate({
        "paper_title": "T",
        "n_pages": 2,
        "equations": [],
        "sections": [
            {
                "entity_id": "abstract",
                "section_header": "abstract",
                "section_content": "abs",
                "page_index": 0,
                "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                "paragraphs": [],
                "sentences": [],
            },
            {
                "entity_id": "sec_0",
                "section_header": "Introduction",
                "section_content": "intro",
                "page_index": 0,
                "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                "paragraphs": [],
                "sentences": [],
            },
            {
                "entity_id": "sec_1",
                "section_header": "3. Method",
                "section_content": "method",
                "page_index": 1,
                "box": {"page": 1, "l": 0, "t": 0, "w": 1, "h": 1},
                "paragraphs": [],
                "sentences": [],
            },
        ],
    })
    filtered = prepare_papermage_result_for_llm(papermage)
    headers = [s["section_header"] for s in filtered["sections"]]
    assert "Introduction" not in headers
    assert "3. Method" in headers
    assert "abstract" in headers


def test_key_entities_result_rejects_empty_and_malformed_output():
    ok = KeyEntitiesResult.model_validate(
        {"entities": [{"content_type": "sentence", "entity_id": "sen_1", "section_id": "sec_2"}]}
    )
    assert ok.entities[0].content == ""  # filled later by hydrate_entity_contents

    for bad in ({"entities": []}, {"sections": []}, {"entities": [{"entity_id": "x", "content_type": "figure"}]}):
        with pytest.raises(ValueError):
            KeyEntitiesResult.model_validate(bad)


def test_code_match_contract_requires_correspondence_reasoning():
    match_schema = code_matches_schema["properties"]["matches"]["items"]

    assert "reasoning" in match_schema["properties"]
    assert "reasoning" in match_schema["required"]


def test_stored_legacy_sections_migrate_to_matches():
    raw = {
        "paper_title": "Paper",
        "sections": [
            {
                "section_id": "sec_1",
                "section_header": "Method",
                "section_description": "Legacy correspondence explanation",
                "code_snippets": [
                    {
                        "content": "x = 1",
                        "filepath": "train.py",
                        "start_line": 1,
                        "end_line": 2,
                    }
                ],
            }
        ],
    }
    out = KeySectionsCodeResult.model_validate(raw)
    assert out.paper_title == "Paper"
    assert len(out.matches) == 1
    assert out.matches[0].entity_id == "sec_1"
    assert out.matches[0].content_type == "section"
    assert out.matches[0].description == "Legacy correspondence explanation"
    assert len(out.matches[0].code_snippets) == 1


def test_match_from_localization_joins_entity_and_result():
    entity = ContentEntity(
        content_type="sentence",
        entity_id="sen_1",
        content="We use ResNet.",
        section_id="sec_2",
    )
    localized = ContentToCodeResult.model_validate(
        {
            "reasoning": "The model constructor instantiates ResNet50.",
            "verdict": "implemented",
            "code_snippets": [
                {"content": "ResNet50()", "filepath": "model.py", "start_line": 10, "end_line": 12}
            ],
            "planner_candidates": ["ignored diagnostics"],
        }
    )
    row = _match_from_localization(entity, localized)
    assert row.entity_id == "sen_1"
    assert row.content_type == "sentence"
    assert row.content == "We use ResNet."
    assert row.section_id == "sec_2"
    assert row.reasoning == "The model constructor instantiates ResNet50."
    assert row.verdict == "implemented"
    assert len(row.code_snippets) == 1

    section = ContentEntity(content_type="section", entity_id="sec_3", content="Method")
    assert _match_from_localization(section, localized).section_id == "sec_3"


def test_to_repo_relative_filepath_strips_checkout_prefix(tmp_path: Path):
    repo = tmp_path / "repo"
    nested = repo / "src" / "train.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("x = 1\n", encoding="utf-8")

    absolute = str(nested)
    assert to_repo_relative_filepath(absolute, repo) == "src/train.py"
    assert to_repo_relative_filepath("./src/train.py", repo) == "src/train.py"
    assert to_repo_relative_filepath("src/train.py", repo) == "src/train.py"


def test_to_repo_relative_filepath_unrelated_absolute_prefix(tmp_path: Path):
    repo = tmp_path / "checkout"
    target = repo / "models" / "resnet.py"
    target.parent.mkdir(parents=True)
    target.write_text("pass\n", encoding="utf-8")

    # Simulate a developer's local clone path that isn't the temp checkout.
    foreign = Path("/Users/someone/Desktop/Programming/intervention/models/resnet.py")
    assert to_repo_relative_filepath(str(foreign), repo) == "models/resnet.py"


def test_hydrate_code_snippet_filepaths(tmp_path: Path):
    repo = tmp_path / "repo"
    file_a = repo / "lib" / "a.py"
    file_a.parent.mkdir(parents=True)
    file_a.write_text("a = 1\n", encoding="utf-8")

    code_result = {
        "paper_title": "Intervention",
        "matches": [
            {
                "entity_id": "sen_1",
                "content_type": "sentence",
                "content": "We train the model.",
                "code_snippets": [
                    {
                        "content": "a = 1",
                        "filepath": str(file_a),
                        "start_line": 1,
                        "end_line": 1,
                    },
                    {
                        "content": "b = 2",
                        "filepath": "./lib/b.py",
                        "start_line": 2,
                        "end_line": 3,
                    },
                ],
            }
        ],
        "code_snippets": [
            {
                "content": "a = 1",
                "filepath": str(file_a),
                "start_line": 1,
                "end_line": 1,
            }
        ],
    }

    out = hydrate_code_snippet_filepaths(code_result, repo)
    assert out is code_result
    assert out["matches"][0]["code_snippets"][0]["filepath"] == "lib/a.py"
    assert out["matches"][0]["code_snippets"][1]["filepath"] == "lib/b.py"
    assert out["code_snippets"][0]["filepath"] == "lib/a.py"


def test_hydrate_entity_contents():
    papermage = PaperMageResult.model_validate({
        "paper_title": "T",
        "n_pages": 1,
        "equations": [
            {
                "entity_id": "eq_0",
                "equation_content": "L = x + y",
                "page_index": 1,
                "box": {"page": 1, "l": 0, "t": 0, "w": 1, "h": 1},
            }
        ],
        "sections": [
            {
                "entity_id": "sec_1",
                "section_header": "Method",
                "section_content": "We train a model. It uses ResNet.",
                "page_index": 0,
                "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                "paragraphs": [{"entity_id": "prg_1", "paragraph_content": "We train a model. It uses ResNet.",
                                "page_index": 0, "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1}}],
                "sentences": [
                    {
                        "entity_id": "sen_1",
                        "sentence_content": "We train a model.",
                        "page_index": 0,
                        "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                    },
                    {
                        "entity_id": "sen_2",
                        "sentence_content": "It uses ResNet.",
                        "page_index": 0,
                        "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                    },
                ],
            }
        ],
    })
    entities = [
        ContentEntity(content_type="section", entity_id="sec_1"),
        ContentEntity(content_type="sentence", entity_id="sen_2", section_id="sec_1"),
        ContentEntity(content_type="equation", entity_id="eq_0"),
        ContentEntity(content_type="paragraph", entity_id="prg_1"),
    ]
    hydrate_entity_contents(entities, papermage)
    assert entities[3].content == "We train a model. It uses ResNet."
    assert entities[3].section_id == "sec_1"
    assert entities[0].content == "We train a model. It uses ResNet."
    assert entities[1].content == "It uses ResNet."
    assert entities[1].section_id == "sec_1"
    assert entities[2].content == "L = x + y"


def test_hydrate_entity_contents_sentence_without_section_id():
    papermage = PaperMageResult.model_validate({
        "paper_title": "T",
        "n_pages": 1,
        "equations": [],
        "sections": [
            {
                "entity_id": "sec_1",
                "section_header": "Method",
                "section_content": "It uses ResNet.",
                "page_index": 0,
                "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                "paragraphs": [],
                "sentences": [
                    {
                        "entity_id": "sen_2",
                        "sentence_content": "It uses ResNet.",
                        "page_index": 0,
                        "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                    }
                ],
            }
        ],
    })
    entities = [ContentEntity(content_type="sentence", entity_id="sen_2")]
    hydrate_entity_contents(entities, papermage)
    assert entities[0].content == "It uses ResNet."
    assert entities[0].section_id == "sec_1"


def test_prepare_papermage_result_for_llm_strips_boxes_and_parent_text():
    papermage = PaperMageResult.model_validate({
        "paper_title": "T",
        "n_pages": 1,
        "equations": [
            {
                "entity_id": "eq_0",
                "equation_content": "L = x",
                "page_index": 1,
                "box": {"page": 1, "l": 0, "t": 0, "w": 1, "h": 1},
            }
        ],
        "sections": [
            {
                "entity_id": "sec_1",
                "section_header": "Method",
                "section_content": "body",
                "page_index": 0,
                "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                "paragraphs": [{"entity_id": "prg_0", "paragraph_content": "Method We train.", "page_index": 0,
                                "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                                "sentence_ids": ["sen_1"]}],
                "sentences": [
                    {
                        "entity_id": "sen_1",
                        "sentence_content": "Method We train.",
                        "page_index": 0,
                        "box": {"page": 0, "l": 0, "t": 0, "w": 1, "h": 1},
                    }
                ],
            }
        ],
    })
    llm_view = prepare_papermage_result_for_llm(papermage)
    section = llm_view["sections"][0]
    assert "section_content" not in section
    # Text only on sentences, nested section > paragraph > sentence; no loose sentences left over.
    assert section["paragraphs"] == [
        {
            "entity_id": "prg_0",
            "page_index": 0,
            "sentences": [{"entity_id": "sen_1", "sentence_content": " We train.", "page_index": 0}],
        }
    ]
    assert section["sentences"] == []
    assert "box" not in section
    assert "box" not in llm_view["equations"][0]


def test_rank_github_urls_puts_placeholders_last():
    ranked = _rank_github_urls(
        [
            "https://github.com/ANONYMOUS/Concord.In",
            "https://github.com/Farid-Karimli/DeepRead",
            "https://github.com/ANONYMOUS/Concord",
        ]
    )
    assert ranked[0] == "https://github.com/Farid-Karimli/DeepRead"
    assert is_placeholder_github_url(ranked[1])
    assert is_placeholder_github_url("https://github.com/ANONYMOUS/Concord.In.git")
    assert not is_placeholder_github_url("https://github.com/Farid-Karimli/DeepRead")


def test_nested_projects_keeps_first_party_backend(tmp_path: Path):
    from src.agentic_localization.repo_map import _nested_projects

    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "pyproject.toml").write_text("[project]\nname='app'\n", encoding="utf-8")
    papermage = tmp_path / "backend" / "src" / "papermage"
    papermage.mkdir(parents=True)
    (papermage / "pyproject.toml").write_text("[project]\nname='papermage'\n", encoding="utf-8")
    nested = _nested_projects(tmp_path)
    assert "backend" not in nested
    assert "backend/src/papermage" in nested
