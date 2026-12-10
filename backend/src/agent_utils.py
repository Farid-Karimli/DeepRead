import io
import re
from urllib.parse import urlparse

import pypdf
import anthropic
import json
import pdfplumber
import requests
from bs4 import BeautifulSoup


from pathlib import Path, PurePosixPath

from src.config import ANTHROPIC_API_KEY

key_section_schema = {
    "type": "object",
    "properties": {
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "section_name": {
                        "type": "string",
                    },
                    "start_line": {
                        "type": "integer",
                    },
                    "end_line": {
                        "type": "integer",
                    }
                },
                "required": ["section_name", "start_line", "end_line"]
            }
        },
    },
    "required": ["sections", "github_repo_url"]
}

_CONTENT_TYPE_ENUM = ["section", "sentence", "equation"]
# Stage 1 may also pick a whole paragraph; code-to-paper matches stay on _CONTENT_TYPE_ENUM.
_STAGE1_CONTENT_TYPE_ENUM = ["section", "paragraph", "sentence", "equation"]

_ENTITY_ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "content_type": {"type": "string", "enum": _STAGE1_CONTENT_TYPE_ENUM},
        "entity_id": {"type": "string"},
        #"content": {"type": "string"},
        "section_id": {"type": "string"},
    },
    "required": ["content_type", "entity_id"],
}

key_entities_schema = {
    "type": "object",
    "properties": {
        "entities": {
            "type": "array",
            "items": _ENTITY_ITEM_SCHEMA,
        },
    },
    "required": ["entities"],
}

# Backward-compatible alias
key_section_schema_v2 = key_entities_schema

_CODE_SNIPPET_SCHEMA = {
    "type": "object",
    "properties": {
        "content": {"type": "string"},
        "filepath": {"type": "string"},
        "start_line": {"type": "integer"},
        "end_line": {"type": "integer"},
    },
    "required": ["content", "filepath", "start_line", "end_line"],
}

_MATCH_ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "entity_id": {"type": "string"},
        "content_type": {"type": "string", "enum": _STAGE1_CONTENT_TYPE_ENUM},
        "content": {"type": "string"},
        "section_id": {"type": "string"},
        "reasoning": {
            "type": "string",
            "description": (
                "A concise explanation of how the paper content corresponds "
                "to the selected code."
            ),
        },
        "code_snippets": {
            "type": "array",
            "items": _CODE_SNIPPET_SCHEMA,
        },
    },
    "required": [
        "entity_id",
        "content_type",
        "content",
        "reasoning",
        "code_snippets",
    ],
}

code_matches_schema = {
    "type": "object",
    "properties": {
        "paper_title": {"type": "string"},
        "matches": {
            "type": "array",
            "items": _MATCH_ITEM_SCHEMA,
        },
    },
    "required": ["matches"],
}

# Backward-compatible alias
code_section_schema = code_matches_schema

single_content_map_schema = {
    "type": "object",
    "properties": {
        "code_snippets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                    },
                    "filepath": {
                        "type": "string",
                    },
                    "start_line": {
                        "type": "integer",
                    },
                    "end_line": {
                        "type": "integer",
                    },
                },
                "required": ["content", "filepath", "start_line", "end_line"],
            },
        },
    },
    "required": ['code_snippets']
}

# Agent 1 of the two-agent localization pipeline: file + anchor symbol only, no
# line numbers. Spans come from the repo map's symbol table, not from the model.
# Shape matches Anthropic structured outputs (additionalProperties false; every
# property listed in required).
planner_schema = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "verdict": {"type": "string"},
        "candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "filepath": {"type": "string"},
                    "anchor_symbol": {"type": "string"},
                    "confidence": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["filepath", "anchor_symbol", "confidence", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["reasoning", "verdict", "candidates"],
    "additionalProperties": False,
}

resolver_schema = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "verdict": {
            "type": "string",
            "enum": ["implemented", "not_implemented", "not_applicable"],
        },
        "symbols": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "filepath": {"type": "string"},
                    "name": {"type": "string"},
                    "spans": {"type": "array", "items": {"type": "integer"}},
                    "confidence": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["filepath", "name", "spans"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["reasoning", "verdict", "symbols"],
    "additionalProperties": False,
}

single_code_map_schema = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "verdict": {"type": "string"},
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "entity_type": {"type": "string", "enum": _CONTENT_TYPE_ENUM},
                    "entity_id": {"type": "string"},
                    "description": {"type": "string"},
                    "section_id": {"type": "string"},
                    "sentence_id": {"type": "string"},
                },
                "required": ["entity_type", "entity_id", "description"],
            },
        },
    },
    "required": ["reasoning", "verdict", "matches"],
}


GITHUB_URL_RE = re.compile(r"https?://(?:www\.)?github\.com/[^\s<>()\[\]{}\"']+", re.IGNORECASE)
GITHUB_IO_URL_RE = re.compile(r"https?://(?:[a-z0-9-]+\.)*[a-z0-9-]+\.github\.io(?:/[^\s<>()\[\]{}\"']*)?", re.IGNORECASE)


def _clean_extracted_url(url: str) -> str:
    return url.strip().rstrip(".,;:)]}>")


_PLACEHOLDER_GITHUB_OWNERS = frozenset({"anonymous", "anon", "anonymized"})


def _github_owner(url: str) -> str:
    parts = [p for p in urlparse(url).path.split("/") if p]
    return parts[0] if parts else ""


def is_placeholder_github_url(url: str) -> bool:
    return _github_owner(url).lower() in _PLACEHOLDER_GITHUB_OWNERS


def _rank_github_urls(urls: list[str]) -> list[str]:
    """Prefer real owner/repo links over double-blind placeholders."""
    unique: list[str] = []
    seen: set[str] = set()
    for url in urls:
        if url in seen:
            continue
        seen.add(url)
        unique.append(url)
    return sorted(unique, key=lambda url: (is_placeholder_github_url(url), url.lower()))


def _extract_first_json_object(text: str) -> str | None:
    start = text.find("{")
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False

    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:idx + 1]

    return None


def _parse_json_result(raw_text: str) -> dict | None:
    cleaned = raw_text.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        candidate = _extract_first_json_object(cleaned)
        if candidate is None:
            return None
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            return None


def to_repo_relative_filepath(filepath: str, repo_root: str | Path) -> str:
    """Convert an absolute or cwd-prefixed path into a repo-relative posix path.

    Stage-2 models often emit absolute checkout paths (the agent cwd). Those break
    GitHub content fetches, which require paths relative to the repository root.
    """
    if not isinstance(filepath, str):
        return ""
    raw = filepath.replace("\\", "/").strip()
    if not raw:
        return raw

    root = Path(repo_root).resolve()
    candidate = Path(filepath)

    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(root).as_posix()
        except (ValueError, OSError):
            pass

        root_posix = root.as_posix().rstrip("/")
        if raw.startswith(root_posix + "/"):
            return raw[len(root_posix) + 1 :]

        # Unrelated absolute prefix (e.g. a developer's local clone): keep the
        # longest suffix that still resolves under the checkout.
        parts = list(PurePosixPath(raw).parts)
        start = 1 if parts and parts[0] == "/" else 0
        for i in range(start, len(parts)):
            rel = PurePosixPath(*parts[i:])
            if rel.parts and (root / Path(rel)).exists():
                return rel.as_posix()

        return raw.lstrip("/")

    while raw.startswith("./"):
        raw = raw[2:]
    return PurePosixPath(raw).as_posix().lstrip("/")


def hydrate_code_snippet_filepaths(
    code_result: dict | None,
    repo_root: str | Path,
) -> dict | None:
    """Rewrite snippet filepaths in a stage-2 mapping result to be repo-relative.

    Mutates ``code_result`` in place when it is a dict. Handles both the
    analyze_paper shape (``matches[].code_snippets``) and the single-content
    shape (top-level ``code_snippets``).
    """
    if not isinstance(code_result, dict):
        return code_result

    def _hydrate_list(snippets: object) -> None:
        if not isinstance(snippets, list):
            return
        for snip in snippets:
            if isinstance(snip, dict) and isinstance(snip.get("filepath"), str):
                snip["filepath"] = to_repo_relative_filepath(snip["filepath"], repo_root)

    matches = code_result.get("matches")
    if isinstance(matches, list):
        for match in matches:
            if isinstance(match, dict):
                _hydrate_list(match.get("code_snippets"))

    _hydrate_list(code_result.get("code_snippets"))
    return code_result


def extract_paper_info(paper_input: str | bytes) -> dict:
    
    if isinstance(paper_input, bytes):
        paper_content = ""

        with pdfplumber.open(io.BytesIO(paper_input)) as pdf:
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    paper_content += text
    else:
        paper_content = paper_input
                
    client = anthropic.Anthropic(
        api_key=ANTHROPIC_API_KEY
    )
    system_prompt = f"""
    You're a PDF extractor agent. You'll be given a PDF file and asked to extract information. Respond only with the requested information in a structured JSON format: \n\n{{ \n\"attribute1\": <value1>,\n...\n}}"
    """

    prompt_text = f"Give me the title and authors of this paper: \n\n {paper_content}"
    fallback_prompt_text = (
        "Return ONLY valid JSON with keys title and authors (both strings). "
        "No markdown fences and no extra commentary.\n\n"
        f"Paper:\n{paper_content}"
    )

    for attempt in range(2):
        message = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=1000,
            temperature=0 if attempt > 0 else 1,
            system=system_prompt,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": prompt_text if attempt == 0 else fallback_prompt_text
                        }
                    ]
                }
            ],
            thinking={
                "type": "disabled"
            },
            output_config={
                "format": {
                    "type": "json_schema",
                    "schema": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "authors": {"type": "string"}
                        },
                        "required": ["title", "authors"],
                        "additionalProperties": False,
                    }
                },
            }
        )

        response_text = ""
        if isinstance(message.content, list) and len(message.content) > 0:
            first_block = message.content[0]
            response_text = getattr(first_block, "text", "") or ""

        parsed = _parse_json_result(response_text)
        if isinstance(parsed, dict):
            title = parsed.get("title")
            authors = parsed.get("authors")
            if isinstance(title, str) and isinstance(authors, str):
                return {"title": title, "authors": authors}

    raise ValueError("Failed to parse title/authors JSON from model response.")

def _extract_annotation_uris(raw: bytes) -> list[str]:
    """
    Pull URIs from PDF link annotations. Project-page links are frequently
    embedded as link annotations on visible text (e.g. "Project Page") rather
    than appearing as raw URLs, and pdfplumber's `hyperlinks` list does not
    reliably surface them, so we read the annotation `/A /URI` entries directly.
    """
    uris: list[str] = []
    try:
        reader = pypdf.PdfReader(io.BytesIO(raw))
    except Exception:
        return uris

    for page in reader.pages:
        annots = page.get("/Annots")
        if not annots:
            continue
        for annot in annots:
            try:
                obj = annot.get_object()
            except Exception:
                continue
            action = obj.get("/A")
            if not action:
                continue
            uri = action.get("/URI")
            if isinstance(uri, str) and uri:
                uris.append(uri)
    return uris


def _extract_pdf_text(raw: bytes) -> str:
    """Concatenate the visible text of every page in the PDF."""
    parts: list[str] = []
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for page in pdf.pages:
            parts.append(page.extract_text() or "")
    return "\n".join(parts)


def _find_github_urls(text: str) -> list[str]:
    """All github.com URLs appearing in `text`, de-duplicated."""
    return sorted({_clean_extracted_url(m.group(0)) for m in GITHUB_URL_RE.finditer(text)})


def _find_io_urls(text: str) -> list[str]:
    """All *.github.io URLs appearing in `text`, de-duplicated."""
    return sorted({_clean_extracted_url(m.group(0)) for m in GITHUB_IO_URL_RE.finditer(text)})


def _find_repo_from_io_page(page_url: str) -> str | None:
    """
    Visit a *.github.io project page and return the most likely github.com
    repository link on it (typically behind a "Code" button), or None.
    """
    try:
        repo_links = extract_github_repo_links(page_url)
    except Exception:
        return None
    if not repo_links:
        return None
    ranked = rank_candidates(repo_links, page_url)
    return ranked[0] if ranked else None


def extract_github_urls_from_pdf(raw: bytes) -> list[str]:
    """
    Find the GitHub repository URL for a paper, trying in order:
      1. github.com links in the PDF text
      2. github.com links in the PDF link annotations
      3. *.github.io links in the PDF text, resolved to a repo on that page
      4. *.github.io links in the PDF annotations, resolved to a repo on that page

    Returns a list of candidate github.com URLs (so the caller can normalize and
    pick the first valid one). Raises ValueError if every stage fails.
    """
    pdf_text = _extract_pdf_text(raw)
    annotation_text = "\n".join(_extract_annotation_uris(raw))

    # Collect github.com links from text and annotations together. Returning
    # from the first source used to hide the real repo when a double-blind
    # placeholder appeared in the body text (and alphabetical sort then put
    # ANONYMOUS ahead of the actual owner).
    github_urls = _rank_github_urls(
        _find_github_urls(pdf_text) + _find_github_urls(annotation_text)
    )
    if github_urls:
        return github_urls

    # 3 & 4: github.io project pages, text first then annotations. Visit each and
    # extract the backing repository (usually a "Code" button).
    for source in (pdf_text, annotation_text):
        for io_url in _find_io_urls(source):
            repo = _find_repo_from_io_page(io_url)
            if repo:
                return [repo]

    raise ValueError("No GitHub repository URL found in the PDF.")


def extract_github_repo_links(page_url: str) -> list[str]:
    resp = requests.get(page_url, timeout=10)
    soup = BeautifulSoup(resp.text, "html.parser")
    
    seen = set()
    candidates = []
    
    for tag in soup.find_all("a", href=True):
        href = tag["href"]
        # Normalize relative URLs
        if href.startswith("/"):
            parsed = urlparse(page_url)
            href = f"{parsed.scheme}://{parsed.netloc}{href}"
        
        # Only keep github.com/owner/repo shaped URLs
        match = re.match(r'https://github\.com/([^/]+)/([^/?#]+)', href)
        if match and href not in seen:
            seen.add(href)
            candidates.append(href)

    return candidates

def rank_candidates(candidates: list[str], page_url: str) -> list[str]:
    def score(url: str) -> int:
        s = 0
        path = urlparse(url).path.lower().strip("/")
        parts = path.split("/")
        
        # Penalize non-repo links
        if len(parts) != 2:           return -100  # e.g. github.com/org
        if parts[1] in ("issues", "pulls", "wiki", "releases"): return -50
        
        # Prefer links in prominent positions (Code button, etc.)
        # (you'd pass tag context here — see note below)
        
        # Prefer if owner matches page domain
        page_domain = urlparse(page_url).netloc  # e.g. mylab.github.io
        if parts[0] in page_domain:
            s += 10
        
        # Prefer links with "code" or "github" anchor text
        # (also requires tag context)
        
        return s
    
    return sorted(candidates, key=score, reverse=True)

if __name__ == "__main__":
    with open("./papers/mistakes.pdf", "rb") as f:
        paper_content = f.read()
    urls = extract_github_urls_from_pdf(paper_content)
    print(urls)
