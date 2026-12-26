import json
from datetime import date
from unittest.mock import Mock

from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.sec_filings import (
    _CATEGORY_TERMS,
    _recent_filings,
    get_sec_operational_evidence,
)


def _response(*, payload=None, text="", status=200):
    response = Mock()
    response.status_code = status
    response.text = text
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    return response


def test_sec_provider_filters_future_filings_and_preserves_source_url(monkeypatch):
    set_config({"sec_user_agent": "Test test@example.com", "operational_max_filings": 4})
    tickers = {"0": {"ticker": "TEST", "cik_str": 1234, "title": "Test Company"}}
    submissions = {
        "filings": {
            "recent": {
                "accessionNumber": ["0000001234-24-000001", "0000001234-24-000002"],
                "filingDate": ["2024-03-01", "2024-04-15"],
                "reportDate": ["2023-12-31", "2024-03-31"],
                "form": ["10-K", "10-Q"],
                "primaryDocument": ["test-10k.htm", "future-10q.htm"],
            }
        }
    }
    filing = "<html><body>The company reported backlog and supply chain bottlenecks.</body></html>"

    def fake_get(url, **kwargs):
        if url.endswith("company_tickers.json"):
            return _response(payload=tickers)
        if "submissions" in url:
            return _response(payload=submissions)
        assert "future-10q" not in url
        return _response(text=filing)

    monkeypatch.setattr("requests.get", fake_get)
    payload = json.loads(get_sec_operational_evidence("TEST", "2024-03-31"))
    assert payload["status"] == "ok"
    assert payload["evidence_records"]
    assert all(record["filing_date"] <= "2024-03-31" for record in payload["evidence_records"])
    assert all(record["source_url"].startswith("https://www.sec.gov/Archives/") for record in payload["evidence_records"])


def test_recent_filings_handles_missing_or_null_nested_payloads():
    analysis_date = date(2024, 3, 31)
    assert _recent_filings({}, analysis_date, limit=4) == []
    assert _recent_filings({"filings": None}, analysis_date, limit=4) == []
    assert _recent_filings({"filings": {"recent": None}}, analysis_date, limit=4) == []


def test_every_topic_found_in_one_filing_reaches_the_analyst(monkeypatch):
    set_config({"sec_user_agent": "Test test@example.com", "operational_max_filings": 4})
    sentences = [
        f"Our {terms[0]} disclosure {'explains the figures in detail ' * 9}and ends with {category}."
        for category, terms in _CATEGORY_TERMS.items()
    ]

    def fake_get(url, **kwargs):
        if url.endswith("company_tickers.json"):
            return _response(payload={"0": {"ticker": "TEST", "cik_str": 1234, "title": "Test"}})
        if "submissions" in url:
            recent = {
                "accessionNumber": ["0000001234-24-000001"],
                "filingDate": ["2024-03-01"],
                "reportDate": ["2023-12-31"],
                "form": ["10-K"],
                "primaryDocument": ["test-10k.htm"],
            }
            return _response(payload={"filings": {"recent": recent}})
        return _response(text=f"<html><body>{' '.join(sentences)}</body></html>")

    monkeypatch.setattr("requests.get", fake_get)
    records = json.loads(get_sec_operational_evidence("TEST", "2024-03-31"))["evidence_records"]
    assert len(records) == 1
    assert [c for c in _CATEGORY_TERMS if c not in records[0]["short_excerpt"]] == []


def test_a_run_of_8ks_does_not_crowd_out_the_annual_and_quarterly_report():
    filings = [(f"2024-03-{day:02d}", "8-K") for day in range(28, 20, -1)]
    filings += [("2024-02-20", "10-K"), ("2023-11-01", "10-Q"), ("2023-08-01", "10-Q")]
    recent = {
        "accessionNumber": [f"0000001234-24-{n:06d}" for n in range(len(filings))],
        "filingDate": [filed for filed, _ in filings],
        "reportDate": [filed for filed, _ in filings],
        "form": [form for _, form in filings],
        "primaryDocument": ["document.htm"] * len(filings),
    }
    chosen = _recent_filings({"filings": {"recent": recent}}, date(2024, 3, 31), limit=4)
    assert [(row["filingDate"], row["form"]) for row in chosen] == [
        ("2024-03-28", "8-K"),
        ("2024-03-27", "8-K"),
        ("2024-02-20", "10-K"),
        ("2023-11-01", "10-Q"),
    ]
    only = _recent_filings({"filings": {"recent": recent}}, date(2024, 3, 31), limit=1)
    assert [row["form"] for row in only] == ["10-K"]
