"""Find the numbers in a claim that its cited evidence does not hold.

Only size, scale and "percent or not" are compared. Whether the number belongs to the
right metric, period or direction is not, and years and dates are skipped.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal
from typing import NamedTuple

from .models import ClaimRecord, EvidenceRecord, finite_number

_SCALES = {
    **dict.fromkeys(("trillion", "tn", "t"), 12),
    **dict.fromkeys(("billion", "bn", "b"), 9),
    **dict.fromkeys(("million", "mn", "m"), 6),
    **dict.fromkeys(("thousand", "k"), 3),
}
_NUMBER = re.compile(
    r"(?<![\w.,])[$€£]?\s?(?P<digits>\d[\d,]*(?:\.\d+)?)"
    r"(?:\s?(?P<scale>trillion|billion|million|thousand|tn|bn|mn|[tbmk])\b|x\b)?"
    r"(?P<percent>\s?(?:%|per\s?cent\b|percentage\s(?:points?)\b))?(?!\w)",
    re.IGNORECASE,
)
_NOT_A_QUANTITY = re.compile(
    r"\b(?:10|8|20|6)-[KQF]\b"
    r"|\b(?:january|february|march|april|may|june|july|august|september|october|november|december)"
    r"\s+\d{1,2}\b"
    r"|(?<![$€£\d.,])\b(?:19|20)\d{2}(?:-\d{2}(?:-\d{2})?)?\b"
    r"(?!\s?(?:%|per\s?cent|trillion|billion|million|thousand)|[.,]\d)",
    re.IGNORECASE,
)
# "$28-32 billion" and "from 100 to 125 million" give the scale only once.
_RANGE = re.compile(
    r"(?<![\w.,])(\d[\d,]*(?:\.\d+)?)(?=\s?(?:[-\u2013]|to|and)\s?[$€£]?\d[\d,]*(?:\.\d+)?"
    r"(\s?(?:(?:trillion|billion|million|thousand|tn|bn|mn)\b|per\s?cent\b|%)))",
    re.IGNORECASE,
)
_UNIT_SCALE = re.compile(r"\b(trillion|billion|million|thousand|tn|bn|mn)s?\b", re.IGNORECASE)
_TABLE_SCALE = re.compile(r"\bin (trillion|billion|million|thousand)s\b", re.IGNORECASE)
_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")
_MAX_ROUNDING = Decimal("0.05")


class _Quantity(NamedTuple):
    text: str
    value: Decimal
    half_step: Decimal
    is_percent: bool
    has_scale: bool


def numbers_missing_from_evidence(
    claim: ClaimRecord, evidence: Iterable[EvidenceRecord]
) -> list[str]:
    """Return the claim's numbers, as written, that no cited record holds."""
    held = [quantity for record in evidence for quantity in _evidence_quantities(record)]
    missing = [
        claimed.text
        for claimed in _claim_quantities(claim)
        if not any(_matches(claimed, quantity) for quantity in held)
    ]
    return list(dict.fromkeys(missing))


def states_a_number(claim: ClaimRecord) -> bool:
    """Return whether the claim holds any number that could be checked."""
    return bool(_claim_quantities(claim))


def value_and_unit(record: EvidenceRecord) -> tuple[Decimal | str, str]:
    """Return a record's value with the scale worked in, and its unit without the scale."""
    unit = " ".join(_UNIT_SCALE.sub(" ", record.unit or "").lower().split())
    number = finite_number(record.structured_value)
    if number is None:
        return " ".join(str(record.structured_value).lower().split()), unit
    return Decimal(str(number)).scaleb(_unit_exponent(record.unit)), unit


def _claim_quantities(claim: ClaimRecord) -> list[_Quantity]:
    stated = claim.metadata.get("stated_value")
    quantities = _quantities(claim.text) + _quantities(str(stated or ""))
    if claim.numerical_value is not None:
        quantities.append(_with_unit(claim.numerical_value, claim.unit))
    return quantities


def _evidence_quantities(record: EvidenceRecord) -> list[_Quantity]:
    text = record.short_excerpt
    quantities = _quantities(text)
    quantities += [
        _Quantity(word, Decimal(count), Decimal(0), False, False)
        for count, word in enumerate(_WORDS, start=1)
        if re.search(rf"\b{word}\b", text, re.IGNORECASE)
    ]
    table_scale = _TABLE_SCALE.search(text)
    if table_scale:
        exponent = _SCALES[table_scale[1].lower()]
        quantities += [
            quantity._replace(value=quantity.value.scaleb(exponent))
            for quantity in quantities
            if not quantity.has_scale and not quantity.is_percent
        ]
    number = finite_number(record.structured_value)
    if number is not None:
        quantities.append(_with_unit(number, record.unit))
    elif record.structured_value is not None:
        quantities += _quantities(f"{record.structured_value} {record.unit or ''}")
    return quantities


def _quantities(text: str) -> list[_Quantity]:
    found = []
    text = _RANGE.sub(r"\1\2", _NOT_A_QUANTITY.sub(" ", text))
    for match in _NUMBER.finditer(text):
        digits = match["digits"].replace(",", "")
        exponent = _SCALES.get((match["scale"] or "").lower(), 0)
        decimals = len(digits.partition(".")[2])
        found.append(
            _Quantity(
                text=match[0].strip(),
                value=Decimal(digits).scaleb(exponent),
                half_step=Decimal(5).scaleb(exponent - decimals - 1),
                is_percent=match["percent"] is not None,
                has_scale=match["scale"] is not None,
            )
        )
    return found


def _unit_exponent(unit: str | None) -> int:
    scale = _UNIT_SCALE.search(unit or "")
    return _SCALES[scale[1].lower()] if scale else 0


def _with_unit(value: float, unit: str | None) -> _Quantity:
    unit = unit or ""
    exponent = _unit_exponent(unit)
    number = abs(Decimal(str(value)))
    digits = format(number.normalize(), "f")
    return _Quantity(
        text=f"{digits} {unit}".strip(),
        value=number.scaleb(exponent),
        half_step=Decimal(5).scaleb(exponent - len(digits.partition(".")[2]) - 1),
        is_percent=bool(re.search(r"%|per\s?cent", unit, re.IGNORECASE)),
        has_scale=exponent != 0,
    )


def _matches(claimed: _Quantity, held: _Quantity) -> bool:
    """Whether the claim gives the held value, at the precision that the claim is written in."""
    allowed = min(claimed.half_step, abs(held.value) * _MAX_ROUNDING)
    return claimed.is_percent == held.is_percent and abs(claimed.value - held.value) <= allowed
