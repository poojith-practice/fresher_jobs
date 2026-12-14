import json
from unittest.mock import MagicMock

from interview_prep.question_bank_sync import (
    normalize_question_key,
    normalize_topic,
    sync_question_bank,
)


def test_normalize_topic_maps_aliases_and_keywords():
    assert normalize_topic("python3") == "Python"
    assert normalize_topic("Amazon Web Services") == "AWS"
    assert normalize_topic("", "Write a SQL query with GROUP BY and HAVING", "Data Analyst") == "SQL"
    assert normalize_topic("", "What does pandas.DataFrame.dropna() do?", "ML") == "Python"
    assert normalize_topic("", "What is OWASP XSS?", "VAPT") == "Cybersecurity"


def test_normalize_question_key_dedups_punctuation_and_case():
    k1 = normalize_question_key("What is Python's GIL?")
    k2 = normalize_question_key("  what is pythons gil  ")
    assert k1 == k2


def test_sync_question_bank_deduplicates_and_groups_by_topic(tmp_path, monkeypatch):
    assess_file = tmp_path / "assessments_map.json"
    assess_file.write_text(
        json.dumps({
            "https://example.com/1": {
                "company": "Acme",
                "title": "Python Dev",
                "questions": [
                    {
                        "topic": "Python",
                        "q": "What is a Python decorator?",
                        "options": ["A", "B", "C", "D"],
                        "answer": 0,
                        "explanation": "Wraps a function.",
                    },
                    {
                        "topic": "Python",
                        "q": "What is a Python decorator?",
                        "options": ["A", "B", "C", "D"],
                        "answer": 0,
                        "explanation": "Duplicate should be skipped.",
                    },
                ],
            }
        }),
        encoding="utf-8",
    )

    cred_file = tmp_path / "creds.json"
    cred_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_FILE", str(cred_file))

    ws_py = MagicMock()
    ws_py.title = "Python"
    ws_py.row_values.return_value = ["Question"]
    ws_py.col_values.return_value = ["Question"]

    ws_code = MagicMock()
    ws_code.title = "Coding Questions"
    ws_code.row_values.return_value = ["Topic"]
    ws_code.col_values.return_value = ["Topic"]

    mock_sh = MagicMock()
    mock_sh.worksheets.return_value = [ws_py, ws_code]

    mock_gc = MagicMock()
    mock_gc.open_by_key.return_value = mock_sh

    monkeypatch.setattr("gspread.authorize", lambda creds: mock_gc)
    monkeypatch.setattr(
        "google.oauth2.service_account.Credentials.from_service_account_file",
        lambda path, scopes=None: MagicMock(),
    )

    res = sync_question_bank(
        assessments_map_path=str(assess_file),
        spreadsheet_id="sheet-qb",
        coding_items=[{
            "topic": "Python",
            "question": "Reverse a linked list in Python.",
            "difficulty": "Easy",
            "company": "Acme",
            "role": "Python Dev",
        }],
    )
    assert res["synced"] is True
    assert res["mcqs_added"] == 1
    assert res["coding_added"] == 1
    assert ws_py.append_rows.call_count == 1
    assert ws_code.append_rows.call_count == 1
