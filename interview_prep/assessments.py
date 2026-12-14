"""
Skill- & Company-Specific MCQ Assessment Generator
=================================================
Generates 12-15 verified MCQs per job using the 12-key RotatingLLM pool
(OpenRouter + Groq) and caches them in `.github/assessments_map.json`
keyed by lowercase Apply URL.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


ASSESSMENT_PROMPT = """You are a technical hiring assessor for {company}.
Generate a crisp, practical skill assessment of EXACTLY 14 multiple-choice questions for a fresher applying to:
- Role: {title} ({tech_category})
- Company: {company}
- Key Skills / Requirements: {skills}

Rules:
1. Mix technical concepts from the listed skills/role (10 questions) with company-relevant logical/analytical/scenario MCQs (4 questions).
2. Tag every question with a short canonical "topic" (e.g. "Python", "SQL", "Java", "AWS", "Cloud Computing", "Power BI", "Excel", "React", "JavaScript", "Cybersecurity", "Data Analytics", "DSA", "Aptitude & Logic").
3. Difficulty: Fresher / Entry-Level (0-1 yr), clear and unambiguous, 4 options per question.
4. Return ONLY valid JSON (no markdown fences, no commentary) as an array of 12 to 15 objects with this exact schema:
[
  {{
    "topic": "Python",
    "q": "Question text?",
    "options": ["Option A", "Option B", "Option C", "Option D"],
    "answer": 0,
    "explanation": "Brief 1-sentence explanation of why Option A is correct."
  }}
]
Where "answer" is the 0-based integer index (0, 1, 2, or 3) of the correct option."""


def _parse_mcq_json(raw_text: str) -> List[Dict[str, Any]]:
    text = str(raw_text or "").strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    text = re.sub(r"```(?:json)?", "", text, flags=re.I).replace("```", "").strip()
    m = re.search(r"\[\s*\{.*\}\s*\]", text, flags=re.S)
    if m:
        text = m.group(0)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Remove trailing commas before ] or }
        cleaned = re.sub(r",\s*([\]}])", r"\1", text)
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            import ast
            data = ast.literal_eval(cleaned)
    if not isinstance(data, list):
        return []
    valid: List[Dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        q = str(item.get("q") or "").strip()
        opts = item.get("options")
        ans = item.get("answer")
        exp = str(item.get("explanation") or "").strip()
        topic = str(item.get("topic") or "").strip()
        if not q or not isinstance(opts, list) or len(opts) != 4:
            continue
        clean_opts = [str(o).strip() for o in opts]
        if any(not o for o in clean_opts):
            continue
        if not isinstance(ans, int) or ans not in (0, 1, 2, 3):
            continue
        entry = {
            "q": q,
            "options": clean_opts,
            "answer": ans,
            "explanation": exp,
        }
        if topic:
            entry["topic"] = topic
        valid.append(entry)
    return valid[:15]


def generate_mcqs_for_job(job: Dict[str, Any], llm: Any = None) -> List[Dict[str, Any]]:
    """Generates 12-15 MCQs for a single job using RotatingLLM."""
    if llm is None:
        from llm_verifier import RotatingLLM
        llm = RotatingLLM()

    title = str(job.get("title") or "Software / Analyst Fresher").strip()
    company = str(job.get("company") or "Tech Company").strip()
    tech_cat = str(job.get("tech_category") or "Fresher").strip()
    skills = str(job.get("required_skills") or tech_cat or "Problem Solving, Programming, SQL").strip()
    if len(skills) > 350:
        skills = skills[:347] + "..."

    prompt = ASSESSMENT_PROMPT.format(
        company=company,
        title=title,
        tech_category=tech_cat,
        skills=skills,
    )
    raw = llm.invoke(
        [
            {"role": "system", "content": "Return ONLY a valid JSON array of 14 MCQs."},
            {"role": "user", "content": prompt},
        ],
        max_tokens=2500,
    )
    mcqs = _parse_mcq_json(getattr(raw, "content", raw))
    if len(mcqs) < 10:
        raise ValueError(f"LLM returned too few valid MCQs ({len(mcqs)})")
    return mcqs


def ensure_job_assessments(
    jobs: Optional[List[Dict[str, Any]]] = None,
    github_dir: Optional[str] = None,
) -> Dict[str, int]:
    """
    Generates and caches 12-15 MCQs in `.github/assessments_map.json` for every job
    in `jobs` (defaults to today's Sheet1 jobs) that does not already have cached MCQs.
    """
    from google_sheets_sync import get_todays_sheet_jobs
    from llm_verifier import RotatingLLM

    target_jobs = jobs if jobs is not None else get_todays_sheet_jobs()
    base_dir = github_dir or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github"
    )
    os.makedirs(base_dir, exist_ok=True)
    map_path = Path(base_dir) / "assessments_map.json"

    assess_map: Dict[str, Dict[str, Any]] = {}
    if map_path.exists():
        try:
            assess_map = json.loads(map_path.read_text(encoding="utf-8")) or {}
        except Exception:
            assess_map = {}

    if not target_jobs:
        return {"created": 0, "existing": len(assess_map), "failed": 0}

    llm = RotatingLLM()
    created = existing = failed = 0
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for j in target_jobs:
        apply_url = str(j.get("apply_url") or j.get("job_url_direct") or j.get("job_url") or "").strip()
        if not apply_url.startswith("http"):
            continue
        u_key = apply_url.casefold()
        if u_key in assess_map and len(assess_map[u_key].get("questions", [])) >= 12:
            existing += 1
            continue

        try:
            questions = generate_mcqs_for_job(j, llm=llm)
            assess_map[u_key] = {
                "title": str(j.get("title") or ""),
                "company": str(j.get("company") or ""),
                "updated_at": now_iso,
                "questions": questions,
            }
            map_path.write_text(
                json.dumps(assess_map, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            created += 1
        except Exception as exc:
            failed += 1
            print(f"[!] Assessment generation failed for {j.get('company')} - {j.get('title')}: {exc}")

    print(f"[✓] Assessments: {created} generated, {existing} cached, {failed} failed.")
    return {"created": created, "existing": existing, "failed": failed}
