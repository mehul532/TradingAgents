from datetime import date

import pytest

from tradingagents.evidence import (
    OperationalFinding,
    finding_to_claim,
    prepare_evidence,
    render_claim_text,
    validate_citations,
)

ANALYSIS_DATE = date(2024, 3, 31)


def _check(finding, excerpt, *, evidence=None, **fields):
    record = {
        "claim_category": "backlog_and_demand",
        "source_type": "sec_filing",
        "source_title": "Example 10-K",
        "source_url": "https://www.sec.gov/example",
        "publication_date": "2024-02-01",
        "reporting_period": "2023-12-31",
        "ticker": "TEST",
        "short_excerpt": excerpt,
        **(evidence or {}),
    }
    records = prepare_evidence([record], ANALYSIS_DATE)
    claim = finding_to_claim(
        OperationalFinding(
            finding=finding,
            claim_category="backlog_and_demand",
            citation_ids=[records[0].evidence_id],
            **{"disclosure_status": "Reported", "materiality": "high", **fields},
        )
    )
    result = validate_citations(records, [claim], ticker="TEST", analysis_date=ANALYSIS_DATE)
    return claim, result


@pytest.mark.parametrize(
    ("finding", "excerpt"),
    [
        ("Backlog was $9.04 billion.", "Backlog was $9.04 billion at year end."),
        ("Backlog was about $9 billion.", "Backlog was $9.04 billion at year end."),
        ("Backlog was $9,040 million in FY2023.", "Backlog was $9.04 billion at year end."),
        ("Backlog was $125.3 billion.", "Total backlog was $ 125,340 (in millions)."),
        ("One customer made up 40% of revenue.", "A customer represented 40 percent of revenue."),
        ("Capex will be $28-32 billion.", "We plan to invest between $28 billion and $32 billion."),
        ("Backlog rose from 100 to 125 million.", "Backlog was 125 million, up from 100 million."),
        ("Contracts run for 12 months.", "Our contracts have a term of twelve months."),
        ("Book-to-bill was 1.2x on December 31, 2023.", "Our book-to-bill ratio was 1.2."),
        ("The 10-K for 2023 reports backlog.", "The company reported backlog."),
    ],
)
def test_a_number_from_the_source_is_supported(finding, excerpt):
    claim, result = _check(finding, excerpt)
    assert claim.support_status == "supported"
    assert result.valid


@pytest.mark.parametrize(
    "finding",
    [
        "Backlog was $90 billion.",
        "Backlog was $9 million.",
        "Backlog was $9.4 billion.",
        "Backlog grew 9%.",
        "Backlog was $9.04 billion, enough for 30 months.",
    ],
)
def test_a_number_that_the_source_does_not_hold_is_flagged(finding):
    claim, result = _check(finding, "Backlog was $9.04 billion at year end.")
    assert claim.support_status == "unverified_number"
    assert "Number not found in the cited source" in render_claim_text(finding, claim)
    assert [issue.code for issue in result.issues] == ["number_not_in_evidence"]
    assert result.unsupported_high_materiality_claims == 1
    assert not result.valid


@pytest.mark.parametrize(
    ("finding", "excerpt"),
    [
        ("Utilization rose 40%.", "We operate 40 factories."),
        ("Backlog was $1 billion.", "Backlog was $1.4 billion."),
    ],
)
def test_a_percentage_and_a_coarse_rounding_do_not_pass(finding, excerpt):
    claim, _ = _check(finding, excerpt)
    assert claim.support_status == "unverified_number"


@pytest.mark.parametrize(
    ("value", "status"),
    [(9.04, "supported"), ("9.04", "supported"), (90, "unverified_number"), ("90", "unverified_number")],
)
def test_the_structured_value_is_checked_with_its_unit(value, status):
    claim, _ = _check(
        "The company reported backlog.",
        "Backlog was $9.04 billion at year end.",
        structured_value=value,
        unit="USD billion",
        reporting_period="FY2023",
    )
    assert claim.support_status == status


def test_a_structured_value_given_as_text_is_checked_too():
    claim, _ = _check(
        "The company reported backlog.",
        "Backlog was $9.04 billion at year end.",
        structured_value="$90 billion",
    )
    assert claim.support_status == "unverified_number"


def test_the_structured_value_of_the_evidence_counts():
    claim, _ = _check(
        "Backlog was $125 million.",
        "The company reported backlog.",
        evidence={"structured_value": 125, "unit": "USD million"},
    )
    assert claim.support_status == "supported"


def test_a_derived_number_is_labelled_without_failing_the_run():
    claim, result = _check(
        "Backlog grew 25%.",
        "Backlog was $125 million, compared with $100 million a year earlier.",
        disclosure_status="Derivable from reported figures",
    )
    assert claim.support_status == "unverified_number"
    assert [issue.severity for issue in result.issues] == ["warning"]
    assert result.valid
