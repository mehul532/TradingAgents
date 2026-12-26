from datetime import date

import pytest

from tradingagents.evidence import (
    ClaimRecord,
    EvidenceRecord,
    OperationalFinding,
    consolidate_evidence,
    finding_to_claim,
    prepare_evidence,
    render_claim_text,
    stable_evidence_id,
    validate_citations,
)


def _evidence(**overrides):
    data = {
        "claim_category": "backlog_and_demand",
        "source_type": "sec_filing",
        "source_title": "Example 10-K",
        "source_url": "https://www.sec.gov/example",
        "publisher": "SEC",
        "publication_date": "2024-02-01",
        "filing_date": "2024-02-01",
        "reporting_period": "FY2023",
        "ticker": "TEST",
        "short_excerpt": "Backlog was reported for the synthetic test company.",
        "confidence": "high",
        "is_primary_source": True,
        "metadata": {"company_name": "Test Company"},
    }
    data.update(overrides)
    return EvidenceRecord.model_validate(data)


def _claim(citation_ids, **overrides):
    data = {
        "claim_id": "CLM-TEST",
        "text": "The company reported backlog.",
        "claim_category": "backlog_and_demand",
        "materiality": "high",
        "citation_ids": citation_ids,
    }
    data.update(overrides)
    return ClaimRecord.model_validate(data)


def test_stable_evidence_ids_ignore_retrieval_time():
    first = _evidence(retrieved_at="2024-03-01T00:00:00Z")
    second = _evidence(retrieved_at="2025-03-01T00:00:00Z")
    assert stable_evidence_id(first) == stable_evidence_id(second)


def test_prepare_evidence_accepts_none_as_no_records():
    assert prepare_evidence(None, date(2024, 3, 31)) == []


def test_duplicate_sources_are_consolidated():
    records = prepare_evidence(
        [
            _evidence(short_excerpt="Backlog increased."),
            _evidence(
                claim_category="supply_chain",
                short_excerpt="Lead times increased.",
            ),
        ],
        date(2024, 3, 31),
    )
    consolidated = consolidate_evidence(records)
    assert len(consolidated) == 1
    assert "Backlog increased" in consolidated[0].short_excerpt
    assert "Lead times increased" in consolidated[0].short_excerpt
    assert consolidated[0].metadata["claim_categories"] == [
        "backlog_and_demand",
        "supply_chain",
    ]


def test_supported_claim_resolves_existing_primary_source():
    evidence = prepare_evidence([_evidence()], date(2024, 3, 31))
    claim = _claim([evidence[0].evidence_id])
    result = validate_citations(
        evidence,
        [claim],
        ticker="TEST",
        analysis_date=date(2024, 3, 31),
        expected_company_name="Test Company",
    )
    assert result.valid
    assert claim.support_status == "supported"
    assert evidence[0].is_primary_source is True


def test_missing_citation_and_unsupported_high_claim_are_reported():
    claim = _claim(["EVID-MISSING"])
    result = validate_citations(
        [],
        [claim],
        ticker="TEST",
        analysis_date=date(2024, 3, 31),
    )
    codes = {issue.code for issue in result.issues}
    assert {"missing_citation", "unsupported_high_materiality_claim"} <= codes
    assert result.unsupported_high_materiality_claims == 1


def test_wrong_ticker_invalid_url_and_missing_unit_are_reported():
    evidence = prepare_evidence(
        [
            _evidence(
                ticker="WRONG",
                source_url="not-a-url",
                structured_value=42,
                unit=None,
            )
        ],
        date(2024, 3, 31),
    )
    result = validate_citations(
        evidence,
        [],
        ticker="TEST",
        analysis_date=date(2024, 3, 31),
    )
    codes = {issue.code for issue in result.issues}
    assert {"wrong_ticker", "invalid_source_url", "missing_unit"} <= codes


def test_wrong_company_evidence_is_reported_and_not_usable_support():
    evidence = prepare_evidence(
        [_evidence(metadata={"company_name": "Different Company"})],
        date(2024, 3, 31),
    )
    claim = _claim([evidence[0].evidence_id])
    result = validate_citations(
        evidence,
        [claim],
        ticker="TEST",
        analysis_date=date(2024, 3, 31),
        expected_company_name="Test Company",
    )
    assert "wrong_company" in {issue.code for issue in result.issues}
    assert claim.support_status == "unusable"


def test_numerical_claim_requires_unit_and_period():
    evidence = prepare_evidence([_evidence()], date(2024, 3, 31))
    claim = _claim([evidence[0].evidence_id], numerical_value=125)
    result = validate_citations(
        evidence,
        [claim],
        ticker="TEST",
        analysis_date=date(2024, 3, 31),
    )
    assert "incomplete_numerical_claim" in {issue.code for issue in result.issues}


def test_saying_that_something_is_not_disclosed_needs_no_source():
    finding = OperationalFinding(
        finding="Backlog is not disclosed.",
        claim_category="backlog_and_demand",
        disclosure_status="Not disclosed",
        materiality="high",
    )
    claim = finding_to_claim(finding)
    result = validate_citations([], [claim], ticker="TEST", analysis_date=date(2024, 3, 31))
    assert render_claim_text(claim.text, claim) == "Backlog is not disclosed."
    assert result.valid
    assert result.unsupported_high_materiality_claims == 0


def test_an_absence_that_cites_an_unknown_source_is_reported():
    finding = OperationalFinding(
        finding="Backlog is not disclosed.",
        claim_category="backlog_and_demand",
        disclosure_status="Not disclosed",
        citation_ids=["EVID-INVENTED"],
    )
    result = validate_citations(
        [], [finding_to_claim(finding)], ticker="TEST", analysis_date=date(2024, 3, 31)
    )
    assert [issue.code for issue in result.issues] == ["missing_citation"]


def test_a_number_marked_as_not_disclosed_still_needs_a_source():
    finding = OperationalFinding(
        finding="Backlog fell to $9 billion.",
        claim_category="backlog_and_demand",
        disclosure_status="Not disclosed",
        materiality="high",
    )
    claim = finding_to_claim(finding)
    result = validate_citations([], [claim], ticker="TEST", analysis_date=date(2024, 3, 31))
    assert claim.support_status == "unsupported"
    assert not result.valid


@pytest.mark.parametrize(
    ("other", "status"),
    [
        ({"structured_value": 125.0}, "supported"),
        ({"structured_value": 0.125, "unit": "USD billion"}, "supported"),
        ({"structured_value": 100, "reporting_period": "FY2022"}, "supported"),
        ({"structured_value": 40, "unit": "percent of revenue"}, "supported"),
        ({"structured_value": 120}, "conflicting"),
    ],
)
def test_sources_conflict_only_on_the_same_quantity(other, status):
    first = _evidence(structured_value=125, unit="USD million")
    second = _evidence(
        **{"source_url": "https://www.sec.gov/other", "unit": "USD million", **other}
    )
    evidence = prepare_evidence([first, second], date(2024, 3, 31))
    claim = _claim([record.evidence_id for record in evidence])
    result = validate_citations(evidence, [claim], ticker="TEST", analysis_date=date(2024, 3, 31))
    assert claim.support_status == status
    codes = {issue.code for issue in result.issues}
    assert ("source_conflict" in codes) == (status == "conflicting")
