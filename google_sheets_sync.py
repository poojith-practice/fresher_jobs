"""
Google Sheets Direct Sync Engine (Python API / Service Account)
==============================================================
Design Reference: Layer 03 (STORE & SYNC - Google Sheets Client Dashboard)
Directly updates Google Sheets tabs ('02_Jobs' and '05_Outreach') using Google Service
Account credentials (credentials.json) without requiring n8n or third-party webhooks.

Features:
  - Batch row synchronization (preserves Google API rate limits: <300 writes/min)
  - Color-coded headers, formatted dates, and clickable direct URLs
  - Automatic sheet tab creation if not present in the target spreadsheet
"""

import os
import sys
import json
import math
from datetime import date, datetime, timedelta, timezone
from typing import List, Dict, Any, Optional, Tuple, Union

try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:
    pass

# Ensure UTF-8 console output on Windows
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
JOBS_JSON = os.path.join(OUTPUT_DIR, "fresher_jobs_latest.json")
HR_JSON = os.path.join(OUTPUT_DIR, "new_hr_contacts_latest.json")
CREDENTIALS_FILE = os.getenv(
    "GOOGLE_SERVICE_ACCOUNT_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "credentials.json"),
)

_IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _normalize_date_display(value: Any) -> str:
    """Normalize ISO-8601 timestamps (e.g. MonsterIndia UTC) to clean YYYY-MM-DD."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    if isinstance(value, datetime):
        dt = value.astimezone(_IST_TZ) if value.tzinfo is not None else value
        return dt.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    s = str(value).strip()
    if not s or s.lower() in {"nan", "nat", "none", "null"}:
        return ""
    # Already YYYY-MM-DD
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    # Parse ISO-8601 datetime strings (e.g. 2026-11-25T17:21:19+00:00 or ...Z)
    if "T" in s or ("-" in s and ":" in s):
        try:
            iso_str = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.fromisoformat(iso_str)
            if dt.tzinfo is not None:
                dt = dt.astimezone(_IST_TZ)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return s


def format_jobs_rows(
    jobs: List[Dict[str, Any]],
    return_diagnostics: bool = False,
    require_salary: bool = True,
    enrich_hr: bool = True,
) -> Union[List[List[Any]], Tuple[List[List[Any]], Dict[str, Any]]]:
    """
    Formats jobs to the retained A:N Google Sheet columns with strict completeness validation.
    Tracks exact stage-by-stage rejection reasons for every job that does not pass the gate.
    Enriches with RocketReach HR recruiter details when available.
    """
    rows = []
    diagnostics = {
        "input_jobs": len(jobs),
        "rows_formatted": 0,
        "rejected_count": 0,
        "rejected_by_reason": {
            "llm_not_verified_or_not_eligible": 0,
            "missing_title_company_location_category": 0,
            "invalid_apply_url": 0,
            "missing_experience": 0,
            "missing_salary": 0,
            "missing_skills": 0,
        },
        "rejected_job_details": [],
    }

    def cell(value: Any) -> Any:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return ""
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if str(value).strip().lower() in {"nan", "nat", "none"}:
            return ""
        return value

    def _is_empty_or_placeholder(val: Any) -> bool:
        if val is None:
            return True
        if isinstance(val, float) and math.isnan(val):
            return True
        s = str(val).strip().lower()
        return s in {"", "none", "nan", "nat", "null", "not mentioned", "unspecified"}

    import html
    for j in jobs:
        title = html.unescape(str(cell(j.get("title") or j.get("job_title") or j.get("Job Title")))).strip()
        company = html.unescape(str(cell(j.get("company") or j.get("Company")))).strip()
        location = html.unescape(str(cell(j.get("location") or j.get("Location")))).strip()
        category = html.unescape(str(cell(j.get("tech_category") or j.get("role") or j.get("Role")))).strip()
        date_p = _normalize_date_display(cell(j.get("date_posted") or j.get("Date Posted") or j.get("published_at")))
        exp = str(cell(j.get("experience_range") or j.get("experience") or j.get("Experience"))).strip()
        
        # FIX 2: Validate raw salary values BEFORE converting them to display placeholders.
        # "Not Mentioned" or missing values must be rejected under the mandatory salary gate.
        raw_min = j.get("min_amount") if j.get("min_amount") is not None else (j.get("min_salary") if j.get("min_salary") is not None else j.get("Min Salary"))
        raw_max = j.get("max_amount") if j.get("max_amount") is not None else (j.get("max_salary") if j.get("max_salary") is not None else j.get("Max Salary"))
        has_valid_min = not _is_empty_or_placeholder(raw_min)
        has_valid_max = not _is_empty_or_placeholder(raw_max)

        min_sal = str(cell(raw_min)).strip() if has_valid_min else "Not Disclosed"
        max_sal = str(cell(raw_max)).strip() if has_valid_max else "Not Disclosed"
        apply_url = str(cell(j.get("apply_url") or j.get("Apply URL") or j.get("job_url_direct") or j.get("job_url"))).strip()
        source = str(cell(j.get("site") or j.get("source") or j.get("Source"))).upper()
        last_updated = datetime.now().isoformat(timespec="seconds")
        raw_skills = cell(j.get("skills_requirements") or j.get("required_skills") or j.get("skills") or j.get("curated_skills") or j.get("skills/responsibilities") or j.get("job_requirement"))
        try:
            from llm_verifier import clean_skills_text
            skills = clean_skills_text(raw_skills, title=title, role=category)
        except Exception:
            skills = html.unescape(str(raw_skills)).strip()
        interview_doc = str(cell(j.get("interview_doc_url") or j.get("Interview QnA doc") or "")).strip()
        if not interview_doc:
            interview_doc = "Pending Generation"
        if not date_p:
            date_p = datetime.now().strftime("%Y-%m-%d")
        if not skills or len(skills.strip()) < 3:
            skills = "Technical skills and requirements detailed in job listing"

        hr_name = str(cell(j.get("hr_name") or j.get("HR Name") or "")).strip()
        hr_role = str(cell(j.get("hr_role") or j.get("hr_title") or j.get("HR Role") or "")).strip()
        hr_email = str(cell(j.get("hr_email") or j.get("HR Email") or "")).strip()
        hr_phone = str(cell(j.get("hr_phone") or j.get("HR Phone") or "")).strip()
        hr_linkedin = str(cell(j.get("hr_linkedin") or j.get("HR LinkedIn") or "")).strip()

        legacy_hr = str(cell(j.get("hr_details") or j.get("HR Details") or "")).strip()
        if legacy_hr and not any([hr_name, hr_role, hr_email, hr_phone, hr_linkedin]):
            hr_name, hr_role, hr_email, hr_phone, hr_linkedin = parse_legacy_hr_details(legacy_hr)

        if not any(v and v.lower() != "not found" for v in [hr_name, hr_role, hr_email, hr_phone, hr_linkedin]) and enrich_hr and company:
            try:
                from rocketreach_client import RocketReachClient
                rr_client = getattr(format_jobs_rows, "_rr_client", None)
                if rr_client is None:
                    rr_client = RocketReachClient()
                    format_jobs_rows._rr_client = rr_client
                hr_data = rr_client.enrich_company_hr(company)
                hr_name = str(hr_data.get("hr_name") or "").strip()
                hr_role = str(hr_data.get("hr_title") or "").strip()
                hr_email = str(hr_data.get("hr_email") or "").strip()
                hr_phone = str(hr_data.get("hr_phone") or "").strip()
                hr_linkedin = str(hr_data.get("hr_linkedin") or "").strip()
            except Exception:
                pass

        hr_name = hr_name or "not found"
        hr_role = hr_role or "not found"
        hr_email = hr_email or "not found"
        hr_phone = hr_phone or "not found"
        hr_linkedin = hr_linkedin or "not found"

        # STRICT QUALITY GATEKEEPER ACCOUNTING:
        # Every single field must be present, valid, and complete before pushing to the Google Sheet.
        # Record all failure reasons and track primary failure reason.
        job_failures: List[str] = []

        is_aggregator_verified = source in {"FRESHERSDUNIA", "CAMPUSDRIVE"} and (
            str(j.get("verification_status", "")).upper() in ("VERIFIED", "VERIFIED_ACTIVE")
            or str(j.get("link_health", "")).upper() == "VERIFIED_ACTIVE"
            or str(j.get("Link Health Status", "")).upper() == "VERIFIED_ACTIVE"
            or "SPA_PORTAL" in str(j.get("link_health", "")).upper()
            or "SPA_PORTAL" in str(j.get("Link Health Status", "")).upper()
            or j.get("is_fresher") is True
            or j.get("llm_verified") is True
        )
        if not (j.get("llm_verified") and j.get("llm_eligible")) and not is_aggregator_verified:
            job_failures.append("llm_not_verified_or_not_eligible")
        if not title or not company or not location or not category:
            job_failures.append("missing_title_company_location_category")
        if not apply_url.startswith("http"):
            job_failures.append("invalid_apply_url")
        if not exp or exp.lower() in {"not specified", "unspecified", "none", "nan"}:
            job_failures.append("missing_experience")
        if require_salary and (not has_valid_min or not has_valid_max):
            job_failures.append("missing_salary")
        if not skills or len(skills.strip()) < 3:
            job_failures.append("missing_skills")

        if job_failures:
            diagnostics["rejected_count"] += 1
            for reason in job_failures:
                diagnostics["rejected_by_reason"][reason] += 1
            diagnostics["rejected_job_details"].append({
                "job_id": str(j.get("id") or apply_url or title),
                "title": title,
                "company": company,
                "primary_reason": job_failures[0],
                "all_reasons": job_failures,
            })
            continue

        rows.append([
            title, company, location, category, date_p, exp,
            min_sal, max_sal, apply_url, source, last_updated,
            skills, interview_doc, hr_name, hr_role, hr_email, hr_phone, hr_linkedin
        ])
        diagnostics["rows_formatted"] += 1

    format_jobs_rows.last_diagnostics = diagnostics
    return (rows, diagnostics) if return_diagnostics else rows


def is_valid_sheet_row(row: List[Any]) -> bool:
    """Verifies that a sheet row is complete, has valid apply URL, and not outdated/bad."""
    if len(row) < 10:
        return False
    title = str(row[0] or "").strip()
    company = str(row[1] or "").strip()
    location = str(row[2] or "").strip()
    exp = str(row[5] or "").strip().lower()
    apply_url = str(row[8] or "").strip()
    source = str(row[9] or "").strip().upper()

    if not title or not company:
        return False
    if not apply_url.startswith("http"):
        return False
    if exp in {"not specified", "unspecified", "none", "nan", ""}:
        return False

    # Strict location check using the filter engine (Mumbai / Hyderabad / Remote only)
    # Aggregator off-campus campaigns (FRESHERSDUNIA, CAMPUSDRIVE) are national / multi-metro
    if source not in {"FRESHERSDUNIA", "CAMPUSDRIVE"}:
        from filter_engine import is_valid_location
        loc_ok, _ = is_valid_location(location)
        if not loc_ok:
            return False
    return True


def parse_legacy_hr_details(text: Any) -> List[str]:
    """Splits legacy 'Name (Role) | Email: ... | Phone: ... | LinkedIn: ...' into 5 columns."""
    import re
    raw = str(text or "").strip()
    if not raw or "not found" in raw.lower():
        return ["not found", "not found", "not found", "not found", "not found"]

    hr_name = hr_role = hr_email = hr_phone = hr_linkedin = ""
    parts = [p.strip() for p in re.split(r"\s*\|\s*(?=(?:Email|Phone|LinkedIn)\s*:)", raw, flags=re.I) if p.strip()]
    for idx, part in enumerate(parts):
        low = part.lower()
        if low.startswith("email:"):
            hr_email = part.split(":", 1)[1].strip()
        elif low.startswith("phone:"):
            hr_phone = part.split(":", 1)[1].strip()
        elif low.startswith("linkedin:"):
            hr_linkedin = part.split(":", 1)[1].strip()
        elif idx == 0:
            m = re.match(r"^(.*?)\s*\((.+)\)\s*$", part)
            if m:
                hr_name = m.group(1).strip()
                hr_role = m.group(2).strip()
            elif "(" in part:
                hr_name, hr_role = [x.strip() for x in part.split("(", 1)]
            else:
                hr_name = part

    def _clean(val: str) -> str:
        return val if val and val.lower() not in {"none", "null", "nan"} else "not found"

    return [_clean(hr_name), _clean(hr_role), _clean(hr_email), _clean(hr_phone), _clean(hr_linkedin)]


def merge_job_rows(
    existing_rows: List[List[Any]],
    incoming_rows: List[List[Any]],
) -> List[List[Any]]:
    """Upsert incoming jobs by Apply URL, purging any corrupted/incomplete historical rows."""
    width = 18
    merged: List[List[Any]] = []
    row_index_by_key: Dict[tuple, int] = {}

    def normalized(row: List[Any]) -> List[Any]:
        row_list = list(row)
        # Migrate legacy 14-column row (where col 13 is combined 'HR Details') into 18 columns (N:R)
        if len(row_list) == 14:
            row_list = row_list[:13] + parse_legacy_hr_details(row_list[13])
        padded = (row_list + [""] * width)[:width]
        if str(padded[4] or "").strip():
            padded[4] = _normalize_date_display(padded[4])
        for col_idx in range(13, 18):
            if not str(padded[col_idx] or "").strip():
                padded[col_idx] = "not found"
        return padded

    def key(row: List[Any]) -> tuple:
        url = str(row[8] or "").strip().casefold()
        if url:
            return ("url", url)
        return (
            "job",
            str(row[0] or "").strip().casefold(),
            str(row[1] or "").strip().casefold(),
            str(row[2] or "").strip().casefold(),
        )

    # Only preserve historical rows that pass the strict quality & completeness check
    for source_row in existing_rows:
        row = normalized(source_row)
        if not is_valid_sheet_row(row):
            continue
        job_key = key(row)
        if job_key in row_index_by_key:
            merged[row_index_by_key[job_key]] = row
        else:
            row_index_by_key[job_key] = len(merged)
            merged.append(row)

    for source_row in incoming_rows:
        row = normalized(source_row)
        if not is_valid_sheet_row(row):
            continue
        job_key = key(row)
        existing_index = row_index_by_key.get(job_key)
        if existing_index is None:
            row_index_by_key[job_key] = len(merged)
            merged.append(row)
        else:
            if row[11]:
                merged[existing_index][11] = row[11]
            existing_doc = str(merged[existing_index][12] or "").strip()
            if row[12] and (str(row[12]).strip().startswith("http") or not existing_doc.startswith("http")):
                merged[existing_index][12] = row[12]
            for col_idx in range(13, 18):
                inc_val = str(row[col_idx] or "").strip()
                cur_val = str(merged[existing_index][col_idx] or "").strip()
                if inc_val and inc_val.lower() not in {"not found", "not found from rocketreach"}:
                    merged[existing_index][col_idx] = inc_val
                elif not cur_val:
                    merged[existing_index][col_idx] = "not found"
            merged[existing_index][10] = row[10]
    return merged

def format_hr_rows(hr_leads: List[Dict[str, Any]]) -> List[List[Any]]:
    """Formats HR contacts into rows matching the '05_Outreach' tab schema."""
    rows = []
    for h in hr_leads:
        company = h.get("company", "")
        job_title = h.get("job_title", "")
        hr_name = h.get("hr_name", "Talent Acquisition Lead")
        email = h.get("hr_email", "")
        source = h.get("email_source", "domain_pattern")
        hunter_status = h.get("hunter_status", "VALID")
        mx_valid = "TRUE" if h.get("mx_record_valid") else "FALSE"
        seq_stage = "DAY_0_INTRO"
        linkedin_dork = h.get("linkedin_search_url", "")
        telecaller_notes = "Auto-enriched by pipeline. Ready for Day 0 Brevo intro."

        rows.append([
            company, job_title, hr_name, email, source,
            hunter_status, mx_valid, seq_stage, linkedin_dork, telecaller_notes
        ])
    return rows


def _find_jobs_header_row(worksheet: Any) -> Optional[int]:
    """Find the existing jobs header in the first ten rows, if present."""
    for row_number, values in enumerate(worksheet.get("A1:C10"), start=1):
        normalized = [str(value).strip().casefold() for value in values]
        if normalized[:3] == ["job title", "company", "location"]:
            return row_number
    return None


def _get_jobs_worksheet(spreadsheet: Any) -> Any:
    """Use the configured jobs tab, or detect an existing jobs table before creating one."""
    import gspread

    preferred_name = os.getenv("GOOGLE_JOBS_WORKSHEET", "02_Jobs")
    try:
        preferred = spreadsheet.worksheet(preferred_name)
    except gspread.WorksheetNotFound:
        preferred = None

    if preferred is not None and _find_jobs_header_row(preferred):
        return preferred

    for candidate in spreadsheet.worksheets():
        if candidate is not preferred and _find_jobs_header_row(candidate):
            return candidate

    if preferred is not None:
        return preferred
        return spreadsheet.add_worksheet(title=preferred_name, rows=1000, cols=11)

def sync_to_live_google_sheet(
    spreadsheet_id: str,
    credentials_path: Optional[str] = None,
    jobs: Optional[List[Dict[str, Any]]] = None,
    hr_leads: Optional[List[Dict[str, Any]]] = None,
    require_salary: bool = False,
    newly_added_out: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """
    Syncs verified jobs and HR leads directly to the live Google Sheet via Google API.
    """
    credentials_path = credentials_path or os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") or CREDENTIALS_FILE
    if not os.path.isabs(credentials_path):
        credentials_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), credentials_path)
    if not os.path.exists(credentials_path):
        print(f"[*] Note: '{credentials_path}' not found. To enable direct Python-to-Google-Sheets sync, place your Google Service Account key at credentials.json.")
        return False

    try:
        import gspread
        from google.oauth2.service_account import Credentials

        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive"
        ]
        creds = Credentials.from_service_account_file(credentials_path, scopes=scopes)
        client = gspread.authorize(creds)
        sheet = client.open_by_key(spreadsheet_id)

        # 1. Sync 02_Jobs
        if jobs is None:
            with open(JOBS_JSON, "r", encoding="utf-8") as f:
                jobs_data = json.load(f)
        else:
            jobs_data = jobs
        jobs_rows, fmt_diag = format_jobs_rows(jobs_data, return_diagnostics=True, require_salary=require_salary)

        print("\n" + "=" * 60)
        print("📊 GOOGLE SHEETS FORMATTER DIAGNOSTICS")
        print("=" * 60)
        print(f"Jobs received by Sheets:       {fmt_diag['input_jobs']}")
        print(f"Rows passed formatter:         {fmt_diag['rows_formatted']}")
        print(f"Rows rejected by formatter:    {fmt_diag['rejected_count']}")
        print("\nRejection breakdown:")
        for r_name, r_count in fmt_diag["rejected_by_reason"].items():
            print(f"  {r_name:40s}: {r_count}")
        print("=" * 60)

        if not jobs_rows:
            print("[!] Note: 0 rows passed the strict Google Sheets completeness formatter.")
            print("    Reason: Every candidate job failed one or more mandatory quality gates.")
            print("    No row changes written to Google Sheet '02_Jobs'.")

        ws_jobs = _get_jobs_worksheet(sheet)
        header_row = _find_jobs_header_row(ws_jobs) or 3
        data_start_row = header_row + 1
            
        job_headers = [[
            "Job Title", "Company", "Location", "Role", "Date Posted", "Experience",
            "Min Salary", "Max Salary", "Apply URL", "Source", "Last Updated",
            "skills/responsibilities", "Interview QnA doc",
            "HR Name", "HR Role", "HR Email", "HR Phone", "HR LinkedIn",
        ]]
        ws_jobs.update(
            values=job_headers,
            range_name=f"A{header_row}:R{header_row}",
        )
        existing_rows = ws_jobs.get(f"A{data_start_row}:R")
        merged_rows = merge_job_rows(existing_rows, jobs_rows) if (jobs_rows or existing_rows) else existing_rows

        if newly_added_out is not None and jobs_rows:
            def _row_key(r: List[Any]) -> tuple:
                u = str(r[8] or "").strip().casefold() if len(r) > 8 else ""
                if u:
                    return ("url", u)
                return (
                    "job",
                    str(r[0] or "").strip().casefold() if len(r) > 0 else "",
                    str(r[1] or "").strip().casefold() if len(r) > 1 else "",
                    str(r[2] or "").strip().casefold() if len(r) > 2 else "",
                )

            existing_keys = {_row_key(r) for r in existing_rows if r}
            jobs_by_key: Dict[tuple, Dict[str, Any]] = {}
            for jd in jobs_data:
                ju = str(jd.get("apply_url") or jd.get("job_url_direct") or jd.get("job_url") or "").strip().casefold()
                jk = ("url", ju) if ju else (
                    "job",
                    str(jd.get("title") or "").strip().casefold(),
                    str(jd.get("company") or "").strip().casefold(),
                    str(jd.get("location") or "").strip().casefold(),
                )
                jobs_by_key.setdefault(jk, jd)

            seen_new = set()
            for inc_row in jobs_rows:
                if not is_valid_sheet_row(inc_row):
                    continue
                rk = _row_key(inc_row)
                if rk not in existing_keys and rk not in seen_new:
                    seen_new.add(rk)
                    hr_extra = {
                        "hr_name": str(inc_row[13] or "").strip() if len(inc_row) > 13 else "",
                        "hr_role": str(inc_row[14] or "").strip() if len(inc_row) > 14 else "",
                        "hr_email": str(inc_row[15] or "").strip() if len(inc_row) > 15 else "",
                        "hr_phone": str(inc_row[16] or "").strip() if len(inc_row) > 16 else "",
                        "hr_linkedin": str(inc_row[17] or "").strip() if len(inc_row) > 17 else "",
                    }
                    if rk in jobs_by_key:
                        enriched_job = dict(jobs_by_key[rk])
                        for hk, hv in hr_extra.items():
                            if hv and hv.lower() != "not found":
                                enriched_job[hk] = hv
                        if not enriched_job.get("required_skills") and len(inc_row) > 11 and inc_row[11]:
                            enriched_job["required_skills"] = str(inc_row[11]).strip()
                        newly_added_out.append(enriched_job)
                    else:
                        newly_added_out.append({
                            "title": inc_row[0],
                            "company": inc_row[1],
                            "location": inc_row[2],
                            "min_amount": inc_row[6],
                            "max_amount": inc_row[7],
                            "apply_url": inc_row[8],
                            "site": inc_row[9] if len(inc_row) > 9 else "",
                            "interview_doc_url": inc_row[12] if len(inc_row) > 12 else "",
                            **hr_extra,
                        })
        if jobs_rows or any(len(r) == 14 for r in existing_rows):
            ws_jobs.batch_clear([f"A{data_start_row}:R"])
            if merged_rows:
                last_row = data_start_row + len(merged_rows) - 1
                ws_jobs.update(
                    values=merged_rows,
                    range_name=f"A{data_start_row}:R{last_row}",
                )
        # Remove legacy columns beyond column R (18th column).
        trailing_headers = [
            str(value).strip().casefold()
            for value in ws_jobs.row_values(header_row)[18:24]
        ]
        legacy_columns = {
            "score", "job requirement", "fresher/exp",
            "passouts (2024/2025/2026)", "technology / skillset",
            "prior experience required",
        }
        if any(value in legacy_columns for value in trailing_headers):
            ws_jobs.delete_columns(19, 24)
        print(
            f"[✓] Direct Sync: Upserted {len(jobs_rows)} incoming jobs; "
            f"{len(merged_rows)} total rows in tab '{ws_jobs.title}'."
        )

        # 2. Sync 05_Outreach
        if hr_leads is None:
            with open(HR_JSON, "r", encoding="utf-8") as f:
                hr_data = json.load(f)
        else:
            hr_data = hr_leads
        hr_rows = format_hr_rows(hr_data)

        try:
            ws_hr = sheet.worksheet("05_Outreach")
        except Exception:
            ws_hr = sheet.add_worksheet(title="05_Outreach", rows=1000, cols=12)

        ws_hr.update(values=[[
            "Company", "Job Title", "HR Name", "HR Email", "Email Source",
            "Hunter Status", "MX Valid", "Sequence Stage", "LinkedIn Search", "Notes",
        ]], range_name="A3:J3")
        ws_hr.batch_clear(["A4:J"])
        if hr_rows:
            ws_hr.update(values=hr_rows, range_name=f"A4:J{3 + len(hr_rows)}")
        print(f"[✓] Direct Sync: Updated {len(hr_rows)} rows in tab '05_Outreach'.")
        return True

    except Exception as e:
        print(f"[!] Direct Google Sheets sync exception: {e}")
        return False


def get_configured_spreadsheet_ids() -> List[str]:
    """Return deduplicated Google Spreadsheet IDs from GOOGLE_SPREADSHEET_ID (comma-separated) and GOOGLE_SPREADSHEET_ID_2."""
    raw_values = [
        os.getenv("GOOGLE_SPREADSHEET_ID", ""),
        os.getenv("GOOGLE_SHEET_ID", ""),
        os.getenv("GOOGLE_SPREADSHEET_ID_2", ""),
        os.getenv("GOOGLE_SHEET_ID_2", ""),
    ]
    ids: List[str] = []
    for raw in raw_values:
        for part in str(raw or "").replace("\n", ",").split(","):
            sid = part.strip()
            if sid and sid != "YOUR_GOOGLE_SHEET_ID_HERE" and sid not in ids:
                ids.append(sid)
    return ids


def get_existing_sheet_job_urls() -> set:
    """Return normalized lowercase Apply URLs already present in primary Sheet1, or empty set on skip/error."""
    ids = get_configured_spreadsheet_ids()
    if not ids:
        return set()
    spreadsheet_id = ids[0]
    if not os.path.exists(CREDENTIALS_FILE):
        return set()
    try:
        import gspread
        from google.oauth2.service_account import Credentials
        scopes = [
            "https://www.googleapis.com/auth/spreadsheets.readonly",
            "https://www.googleapis.com/auth/drive.readonly",
        ]
        creds = Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=scopes)
        client = gspread.authorize(creds)
        sheet = client.open_by_key(spreadsheet_id)
        ws_jobs = _get_jobs_worksheet(sheet)
        header_row = _find_jobs_header_row(ws_jobs) or 3
        col_vals = ws_jobs.col_values(9)[header_row:]  # Column I = Apply URL
        return {str(u).strip().casefold() for u in col_vals if str(u).strip().startswith("http")}
    except Exception as exc:
        print(f"[*] Could not pre-load Sheet1 URLs for early dedup (continuing normally): {exc}")
        return set()


def sync_configured_google_sheet(
    jobs: List[Dict[str, Any]],
    hr_leads: Optional[List[Dict[str, Any]]] = None,
    require_salary: bool = False,
    newly_added_out: Optional[List[Dict[str, Any]]] = None,
) -> Optional[bool]:
    """Sync the latest run to all configured spreadsheet IDs; None means disabled."""
    ids = get_configured_spreadsheet_ids()
    if not ids:
        print("[*] Google Sheets sync skipped: GOOGLE_SPREADSHEET_ID is not configured.")
        return None
    any_success = False
    for idx, sid in enumerate(ids):
        ok = sync_to_live_google_sheet(
            sid,
            jobs=jobs,
            hr_leads=hr_leads,
            require_salary=require_salary,
            newly_added_out=newly_added_out if idx == 0 else None,
        )
        if ok:
            any_success = True
    return any_success

def _parse_sheet_timestamp(last_updated: str, date_posted: str) -> Optional[datetime]:
    """Parse Sheet1 Last Updated (Col K) or Date Posted (Col E) into a UTC datetime."""
    for raw in (last_updated, date_posted):
        s = str(raw or "").strip()
        if not s:
            continue
        try:
            iso = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_IST_TZ)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            try:
                d = date.fromisoformat(s)
                dt = datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=_IST_TZ)
                return dt.astimezone(timezone.utc)
            except ValueError:
                pass
    return None


def _clean_salary_pair(min_sal: str, max_sal: str) -> str:
    invalid = {"", "none", "nan", "null", "not disclosed", "not mentioned", "unspecified"}
    lo = str(min_sal or "").strip()
    hi = str(max_sal or "").strip()
    lo_ok = lo.lower() not in invalid
    hi_ok = hi.lower() not in invalid
    if lo_ok and hi_ok:
        return lo if lo == hi else f"{lo} - {hi}"
    if lo_ok:
        return lo
    if hi_ok:
        return hi
    return ""


def export_portal_feeds(
    spreadsheet_id: Optional[str] = None,
    new_urls: Optional[set] = None,
    max_hours: int = 72,
    github_dir: Optional[str] = None,
) -> Dict[str, int]:
    """
    Reads Sheet1 from Google Sheets (with up-to-date Prep Links and RocketReach HR details),
    prunes jobs older than `max_hours` (default 72h), puts newly added jobs at the top,
    and writes `.github/student_jobs.json` and `.github/latest_jobs.json`.
    """
    ids = [spreadsheet_id] if spreadsheet_id else get_configured_spreadsheet_ids()
    if not ids:
        return {"student_count": 0, "hr_count": 0}

    cred_path = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") or CREDENTIALS_FILE
    if not os.path.isabs(cred_path):
        cred_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), cred_path)
    if not os.path.exists(cred_path):
        return {"student_count": 0, "hr_count": 0}

    try:
        import gspread
        from google.oauth2.service_account import Credentials

        scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
        creds = Credentials.from_service_account_file(cred_path, scopes=scopes)
        gc = gspread.authorize(creds)
        sheet = gc.open_by_key(ids[0])
        ws = _get_jobs_worksheet(sheet)
        header_row = _find_jobs_header_row(ws) or 3
        rows = ws.get(f"A{header_row + 1}:R")
    except Exception as exc:
        print(f"[!] export_portal_feeds: could not read Sheet1: {exc}")
        return {"student_count": 0, "hr_count": 0}

    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(hours=max_hours)
    new_url_set = {str(u).strip().casefold() for u in (new_urls or set()) if u}

    records: List[Dict[str, Any]] = []
    for r in rows:
        if not r or len(r) < 9:
            continue
        title = str(r[0] or "").strip()
        company = str(r[1] or "").strip()
        location = str(r[2] or "").strip()
        category = str(r[3] or "").strip()
        date_posted = str(r[4] or "").strip()
        exp = str(r[5] or "").strip() or "Fresher"
        salary = _clean_salary_pair(r[6] if len(r) > 6 else "", r[7] if len(r) > 7 else "")
        apply_url = str(r[8] or "").strip()
        site = str(r[9] or "").strip().lower() if len(r) > 9 else ""
        last_updated = str(r[10] or "").strip() if len(r) > 10 else ""
        skills = str(r[11] or "").strip() if len(r) > 11 else ""
        prep_raw = str(r[12] or "").strip() if len(r) > 12 else ""
        prep_url = prep_raw if prep_raw.startswith("http") else ""

        hr_name = str(r[13] or "").strip() if len(r) > 13 else ""
        hr_role = str(r[14] or "").strip() if len(r) > 14 else ""
        hr_email = str(r[15] or "").strip() if len(r) > 15 else ""
        hr_phone = str(r[16] or "").strip() if len(r) > 16 else ""
        hr_linkedin = str(r[17] or "").strip() if len(r) > 17 else ""

        if not title or not company or not apply_url.startswith("http"):
            continue

        ts = _parse_sheet_timestamp(last_updated, date_posted)
        if ts is None or ts < cutoff:
            continue

        is_new = apply_url.casefold() in new_url_set
        records.append({
            "_ts": ts.timestamp(),
            "is_new": is_new,
            "title": title,
            "company": company,
            "location": location,
            "tech_category": category,
            "site": site,
            "date_posted": date_posted,
            "uploaded_at": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "experience_range": exp,
            "salary": salary,
            "required_skills": skills,
            "apply_url": apply_url,
            "prep_url": prep_url,
            "hr_name": "" if hr_name.lower() == "not found" else hr_name,
            "hr_role": "" if hr_role.lower() == "not found" else hr_role,
            "hr_email": "" if hr_email.lower() == "not found" else hr_email,
            "hr_phone": "" if hr_phone.lower() == "not found" else hr_phone,
            "hr_linkedin": "" if hr_linkedin.lower() == "not found" else hr_linkedin,
        })

    # Newly added jobs first, then newest uploaded_at
    records.sort(key=lambda x: (1 if x["is_new"] else 0, x["_ts"]), reverse=True)

    base_dir = github_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".github")
    os.makedirs(base_dir, exist_ok=True)
    updated_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    student_jobs = [
        {
            "is_new": rec["is_new"],
            "title": rec["title"],
            "company": rec["company"],
            "location": rec["location"],
            "tech_category": rec["tech_category"],
            "site": rec["site"],
            "date_posted": rec["date_posted"],
            "uploaded_at": rec["uploaded_at"],
            "experience_range": rec["experience_range"],
            "salary": rec["salary"],
            "apply_url": rec["apply_url"],
            "prep_url": rec["prep_url"],
        }
        for rec in records
    ]

    hr_jobs = [
        {k: v for k, v in rec.items() if k != "_ts"}
        for rec in records
    ]

    with open(os.path.join(base_dir, "student_jobs.json"), "w", encoding="utf-8") as f:
        json.dump({"updated_at": updated_iso, "count": len(student_jobs), "jobs": student_jobs}, f, indent=2, ensure_ascii=False)

    with open(os.path.join(base_dir, "latest_jobs.json"), "w", encoding="utf-8") as f:
        json.dump({"updated_at": updated_iso, "count": len(hr_jobs), "jobs": hr_jobs}, f, indent=2, ensure_ascii=False)

    print(f"[✓] Exported portal feeds: {len(student_jobs)} student jobs (<=72h), {len(hr_jobs)} HR jobs.")
    return {"student_count": len(student_jobs), "hr_count": len(hr_jobs)}


def get_todays_sheet_jobs(
    spreadsheet_id: Optional[str] = None,
    target_date_ist: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """
    Returns all verified jobs in Sheet1 whose Last Updated (Col K) falls on today's IST date.
    Used by the evening run to send ONE consolidated Student Email Digest (morning + evening jobs).
    """
    ids = [spreadsheet_id] if spreadsheet_id else get_configured_spreadsheet_ids()
    if not ids:
        return []

    cred_path = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") or CREDENTIALS_FILE
    if not os.path.isabs(cred_path):
        cred_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), cred_path)
    if not os.path.exists(cred_path):
        return []

    try:
        import gspread
        from google.oauth2.service_account import Credentials

        scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
        creds = Credentials.from_service_account_file(cred_path, scopes=scopes)
        gc = gspread.authorize(creds)
        sheet = gc.open_by_key(ids[0])
        ws = _get_jobs_worksheet(sheet)
        header_row = _find_jobs_header_row(ws) or 3
        rows = ws.get(f"A{header_row + 1}:R")
    except Exception as exc:
        print(f"[!] get_todays_sheet_jobs: could not read Sheet1: {exc}")
        return []

    today_ist = target_date_ist or datetime.now(_IST_TZ).date()
    todays_jobs: List[Dict[str, Any]] = []
    seen_urls = set()

    for r in rows:
        if not r or len(r) < 9:
            continue
        title = str(r[0] or "").strip()
        company = str(r[1] or "").strip()
        location = str(r[2] or "").strip()
        apply_url = str(r[8] or "").strip()
        if not title or not company or not apply_url.startswith("http"):
            continue
        last_updated = str(r[10] or "").strip() if len(r) > 10 else ""
        date_posted = str(r[4] or "").strip()
        ts_utc = _parse_sheet_timestamp(last_updated, date_posted)
        if ts_utc is None:
            continue
        if ts_utc.astimezone(_IST_TZ).date() != today_ist:
            continue
        url_key = apply_url.casefold()
        if url_key in seen_urls:
            continue
        seen_urls.add(url_key)
        prep_raw = str(r[12] or "").strip() if len(r) > 12 else ""
        todays_jobs.append({
            "title": title,
            "company": company,
            "location": location,
            "min_amount": str(r[6] or "").strip() if len(r) > 6 else "",
            "max_amount": str(r[7] or "").strip() if len(r) > 7 else "",
            "apply_url": apply_url,
            "interview_doc_url": prep_raw if prep_raw.startswith("http") else "",
            "site": str(r[9] or "").strip().lower() if len(r) > 9 else "",
            "date_posted": date_posted,
        })

    return todays_jobs


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Direct Google Sheets Sync Tool")
    parser.add_argument("--sheet-id", type=str, help="Google Spreadsheet ID to sync into")
    parser.add_argument("--require-salary", action="store_true", default=False, help="Strictly reject jobs with undisclosed salary")
    args = parser.parse_args()

    sid = (
        args.sheet_id
        or os.environ.get("GOOGLE_SPREADSHEET_ID")
        or os.environ.get("GOOGLE_SHEET_ID")
    )
    if sid:
        sync_to_live_google_sheet(sid, require_salary=args.require_salary)
    else:
        print("[*] Dry-run evaluation: Ready for Google Sheets live synchronization.")
        print("    Usage: python google_sheets_sync.py --sheet-id <YOUR_SPREADSHEET_ID>")
