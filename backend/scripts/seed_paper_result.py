"""
Seed an already-computed paper analysis result into Supabase.

Mirrors what /analyze + analyze_paper_task do, without re-running the agent:
    1. Read raw PDF bytes -> derive paper_id = sha256(bytes)
    2. Upload PDF to Supabase storage bucket "papers" (path = paper_id)
    3. Upsert the `papers` row: title, github link, analysis and Papermage results

Usage (from repo root):
    cd backend
    uv run python scripts/seed_paper_result.py \
        --pdf papers/vjepa.pdf \
        --result scripts/out/2506_09985v1.9cfcfde5fb0d.analyze_paper.json

Defaults match the request: pretraining-rl.pdf + pretraining-rl.analyze_paper.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_BACKEND = Path(__file__).resolve().parents[1]
if str(REPO_BACKEND) not in sys.path:
    sys.path.insert(0, str(REPO_BACKEND))

from src.db import (  # noqa: E402
    get_paper_record_by_id,
    is_configured as supabase_configured,
    upload_paper_to_storage,
    upsert_paper,
)
from src.types import PaperRecord  # noqa: E402


def _extract_metadata(result: dict) -> tuple[str | None, str | None]:
    title = result.get("paper_title")
    link = result.get("github_repo_url")
    code_result = result.get("code_result") if isinstance(result, dict) else None
    if not link and isinstance(code_result, dict):
        link = code_result.get("github_repo_url")
    if not title and isinstance(code_result, dict):
        ct = code_result.get("paper_title")
        if isinstance(ct, str):
            title = ct
    return (
        title if isinstance(title, str) else None,
        link if isinstance(link, str) else None,
    )


def seed(pdf_path: Path, result_path: Path, papermage_result_path: Path) -> None:
    if not pdf_path.exists():
        raise SystemExit(f"PDF not found: {pdf_path}")
    if not result_path.exists():
        raise SystemExit(f"Analysis JSON not found: {result_path}")

    raw = pdf_path.read_bytes()
    paper_id = hashlib.sha256(raw).hexdigest()
    print(f"[info] pdf={pdf_path}")
    print(f"[info] result={result_path}")
    print(f"[info] paper_id={paper_id}")

    analysis_result = json.loads(result_path.read_text(encoding="utf-8"))
    papermage_result = None
    # analyze_papers.py writes {"analysis": ..., "processed": ...}; unwrap it.
    if isinstance(analysis_result, dict) and "analysis" in analysis_result:
        papermage_result = analysis_result.get("processed")
        analysis_result = analysis_result["analysis"]
    if papermage_result is None:
        papermage_result = json.loads(papermage_result_path.read_text(encoding="utf-8"))
    if not isinstance(analysis_result, dict) or not isinstance(papermage_result, dict):
        raise SystemExit("Analysis JSON and Papermage JSON must decode to an object/dict")

    title, link = _extract_metadata(analysis_result)
    print(f"[info] paper_title={title!r}")
    print(f"[info] github_repo_url={link!r}")

    if not supabase_configured():
        raise SystemExit("Supabase not configured (SUPABASE_URL/SUPABASE_KEY missing).")

    print("[step] uploading PDF to Supabase storage bucket 'papers'...")
    upload_paper_to_storage(
        paper_name=pdf_path.name,
        paper_id=paper_id,
        paper_content=raw,
    )

    print("[step] upserting Supabase `papers` row...")
    upsert_paper(
        paper_record=PaperRecord(
            id=paper_id,
            paper_title=title or "",
            github_link=link or "",
            created_at=datetime.now(UTC),
            analysis_result=analysis_result,
            papermage_result=papermage_result,
        ),
    )
    record = get_paper_record_by_id(paper_id)
    if record is None or record.analysis_result is None:
        raise SystemExit(f"[error] upsert did not stick for paper_id={paper_id}; see the upsert_paper log above")
    print(f"[ok] papers row id={record.id} title={record.paper_title!r} github_link={record.github_link!r}")

    print(f"[done] paper_id={paper_id}")
    print("[done] frontend can fetch via GET /papers/{paper_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pdf",
        type=Path,
        default=REPO_BACKEND / "papers" / "pretraining-rl.pdf",
        help="Path to the source PDF (used to derive paper_id and upload to storage).",
    )
    parser.add_argument(
        "--result",
        type=Path,
        default=REPO_BACKEND / "pretraining-rl.analyze_paper.json",
        help="Path to the precomputed analyze_paper JSON.",
    )
    parser.add_argument(
        "--papermage",
        type=Path, 
        default=REPO_BACKEND / "pretraining-papermage.json",
        help="Path to the papermage processing result JSON."
    )
    args = parser.parse_args()
    seed(args.pdf.resolve(), args.result.resolve(), args.papermage.resolve())


if __name__ == "__main__":
    main()
