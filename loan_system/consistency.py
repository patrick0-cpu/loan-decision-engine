"""Consistency checks across the application and its documents (step 5a, plain code).

Saved as flags with source = "consistency":

- stated vs documented income: the existing INCOME_MISMATCH rule (calculations.check_rules,
  source "rule"); not repeated here.
- DEPOSITS_INCOME_INCONSISTENT: payroll deposits per month vs stated monthly income.
- PAY_FREQUENCY_INCONSISTENT: number of payroll deposits in the statement period vs the pay
  stub's pay frequency.
- EMPLOYER_NAME_INCONSISTENT: an employer named in the deposits vs the pay stub's employer.

A check that has nothing to compare (no statement, no payroll deposits, no employer printed in
the deposits) records why in its audit row and raises no flag. The tolerances are design values
of this check, separate from RULES.
"""
import json
import math
import re
from datetime import date
from typing import Any, Optional

from loan_system.db import Application

# Deposits are net pay; gross-to-net is usually 65 to 85 %. Outside this band of the stated
# monthly gross income, deposits and stated income disagree.
DEPOSITS_TO_STATED_RANGE = (0.55, 1.25)
PERIOD_DAYS = {"weekly": 7, "biweekly": 14, "semimonthly": 365 / 24, "monthly": 365 / 12}
PAYROLL_WORDS = ("payroll", "salary", "wages", "direct dep", "pay from", "paycheck")
COMPANY_SUFFIXES = r"\b(llc|inc|incorporated|co|corp|corporation|ltd|company|partners|the)\b\.?"


def _fields(app: Application, doc_type: str) -> dict:
    for doc in sorted(app.documents, key=lambda d: d.id):
        if doc.doc_type == doc_type:
            return {k: f.field_value for k, f in doc.latest_fields().items()}
    return {}


def _payroll(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["amount"] > 0
            and any(w in r["description"].lower() for w in PAYROLL_WORDS)]


def _company(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(COMPANY_SUFFIXES, " ", re.sub(r"[^\w\s]", " ", name.lower()))).strip()


def _employer_in(description: str) -> Optional[str]:
    """The employer printed in a payroll deposit's description, if any
    ("Payroll deposit - Northwind Fabrication", "Direct dep from Bluebird Logistics")."""
    m = re.search(r"(?:payroll deposit|direct dep(?:osit)?|salary|pay)\s*(?:-|:|from|–)\s*(.+)$",
                  description, re.I)
    return m.group(1).strip() if m and len(m.group(1).strip()) > 2 else None


def check(app: Application, stated_income: Optional[float]) -> tuple[list[dict], dict]:
    """(flags, notes): each flag {code, severity, evidence}; notes say what each check saw."""
    flags: list[dict] = []
    notes: dict[str, Any] = {}
    stub, bank = _fields(app, "pay_stub"), _fields(app, "bank_statement")
    try:
        rows = json.loads(bank.get("transactions") or "[]")
    except ValueError:
        rows = []
    payroll = _payroll(rows)
    start, end = bank.get("statement_period_start"), bank.get("statement_period_end")
    days = None
    if start and end:
        try:
            days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        except ValueError:
            days = None

    # Deposits vs stated income
    if not stated_income or not payroll or not days:
        notes["deposits_vs_stated_income"] = "not checked: " + (
            "no stated income" if not stated_income else
            "no payroll deposits found on the statement" if not payroll else "no statement period")
    else:
        monthly_deposits = round(sum(r["amount"] for r in payroll) * (365 / 12) / days, 2)
        stated_monthly = round(stated_income / 12, 2)
        ratio = round(monthly_deposits / stated_monthly, 4)
        notes["deposits_vs_stated_income"] = {"monthly_payroll_deposits": monthly_deposits,
                                              "stated_monthly_income": stated_monthly, "ratio": ratio}
        low, high = DEPOSITS_TO_STATED_RANGE
        if not low <= ratio <= high:
            flags.append({"code": "DEPOSITS_INCOME_INCONSISTENT", "severity": "warning", "evidence": {
                "value": ratio, "limit": f"{low} to {high}",
                "monthly_payroll_deposits": monthly_deposits,
                "stated_monthly_income": stated_monthly, "deposits_counted": len(payroll),
                "statement_days": days}})

    # Pay frequency vs deposit pattern
    period = stub.get("pay_period")
    if period not in PERIOD_DAYS or not payroll or not days:
        notes["pay_frequency_vs_deposits"] = "not checked: " + (
            "no pay frequency on the pay stub" if period not in PERIOD_DAYS else
            "no payroll deposits found on the statement" if not payroll else "no statement period")
    else:
        expected = days / PERIOD_DAYS[period]
        allowed = (max(1, math.floor(expected)), max(1, math.ceil(expected)))
        notes["pay_frequency_vs_deposits"] = {"pay_period": period, "payroll_deposits": len(payroll),
                                              "expected_range": list(allowed)}
        if not allowed[0] <= len(payroll) <= allowed[1]:
            flags.append({"code": "PAY_FREQUENCY_INCONSISTENT", "severity": "warning", "evidence": {
                "value": len(payroll), "limit": f"{allowed[0]} to {allowed[1]} deposits for {period} "
                                                f"pay over {days} days",
                "pay_period": period, "statement_days": days,
                "deposit_dates": [r["date"] for r in payroll]}})

    # Employer name across documents
    employer = stub.get("employer")
    named = [n for n in (_employer_in(r["description"]) for r in payroll) if n]
    if not employer or not named:
        notes["employer_name"] = "not checked: " + (
            "no employer on the pay stub" if not employer else "no employer named in the deposits")
    else:
        mismatched = sorted({n for n in named if _company(n) != _company(employer)
                             and _company(n) not in _company(employer)
                             and _company(employer) not in _company(n)})
        notes["employer_name"] = {"pay_stub": employer, "deposits": sorted(set(named))}
        if mismatched:
            flags.append({"code": "EMPLOYER_NAME_INCONSISTENT", "severity": "warning", "evidence": {
                "value": mismatched[0], "limit": f"same employer as the pay stub ({employer})",
                "pay_stub_employer": employer, "deposit_employers": sorted(set(named))}})
    return flags, notes
