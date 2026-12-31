"""Reading a reported value and holding it against the limits.

Values stay as the text that the lab wrote. "0.50" and "0.5" are the same number
but not the same statement, because the digits say how closely it was measured.
Comparing is done with ``Decimal``, so 0.1 is exactly 0.1.
"""

from __future__ import annotations

import re
from decimal import Decimal
from enum import StrEnum

_NUMBER = re.compile(r"-?[0-9]{1,15}(\.[0-9]{1,15})?")


class Verdict(StrEnum):
    WITHIN = "within limits"
    OUTSIDE = "outside limits"
    UNCLEAR = "can't be judged"
    NO_LIMITS = "no limits to judge by"


def number(text: str) -> Decimal:
    """Read a plain number, such as "-4" or "0.50"."""
    if not _NUMBER.fullmatch(text):
        raise ValueError(f"{text!r} is not a plain number")
    return Decimal(text)


def reported(text: str) -> tuple[str, Decimal]:
    """Read a result, which may be "<0.01" when it was too small to measure."""
    sign = text[:1] if text[:1] in ("<", ">") else ""
    return sign, number(text.removeprefix(sign))


def judge(value: str, at_least: str | None, at_most: str | None) -> Verdict:
    """Hold a result against its limits. A value right on a limit is within it.

    "<0.01" is within a maximum of 0.50, but "<1" could be on either side of it.
    That is not a pass, so it comes out as unclear.
    """
    if at_least is None and at_most is None:
        return Verdict.NO_LIMITS
    sign, measured = reported(value)
    answers = set()
    if at_most is not None:
        answers.add(_below(sign, measured, number(at_most)))
    if at_least is not None:
        # The same question upside down.
        turned = {"<": ">", ">": "<", "": ""}[sign]
        answers.add(_below(turned, -measured, -number(at_least)))
    if Verdict.OUTSIDE in answers:
        return Verdict.OUTSIDE
    return Verdict.UNCLEAR if Verdict.UNCLEAR in answers else Verdict.WITHIN


def _below(sign: str, measured: Decimal, limit: Decimal) -> Verdict:
    if sign == "<":  # the true value is anywhere under ``measured``
        return Verdict.WITHIN if measured <= limit else Verdict.UNCLEAR
    if sign == ">":  # the true value is anywhere over ``measured``
        return Verdict.OUTSIDE if measured >= limit else Verdict.UNCLEAR
    return Verdict.WITHIN if measured <= limit else Verdict.OUTSIDE


def describe_limits(at_least: str | None, at_most: str | None, unit: str | None) -> str:
    """The limits in words, such as "0.10 to 0.50 mass %"."""
    if at_least is not None and at_most is not None:
        text = f"{at_least} to {at_most}"
    elif at_most is not None:
        text = f"at most {at_most}"
    elif at_least is not None:
        text = f"at least {at_least}"
    else:
        return ""
    return with_unit(text, unit)


def with_unit(value: str, unit: str | None) -> str:
    return f"{value} {unit}" if unit else value
