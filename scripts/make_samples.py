"""Generate fictional test documents for the Document Reader.

For 20 applicants from historical_loans, writes a pay stub and a bank statement as PDFs to
samples/, each page marked "SAMPLE - NOT A REAL DOCUMENT", plus samples/answer_key.json with the
correct values. Income on the documents matches the applicant's stated income, except for 5
applicants whose pay stub shows 20% to 40% more (planted mismatches).

Phase 3 adds S21 to S25 after them, with their own random seed (--new-seed), so the original
files and their random values never change: S21 to S23 use a different layout (other labels, other
order, one-page statement, deposits naming the employer; S23's deposits name another employer),
S24 has a photo-like pay stub (JPEG) and S25 a photo-like bank statement (PNG): slightly rotated,
noisy, lower contrast. Their answers go to samples/answer_key_new.json; answer_key.json is never
rewritten for them.

Usage: python scripts/make_samples.py [--out samples] [--seed 42] [--new-seed 2026] [--only-new]
"""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))  # the project root, for loan_system
import argparse
import json
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fpdf import FPDF

from loan_system.db import PROJECT_ROOT, load_historical

N_APPLICANTS = 20
N_PLANTED = 5
WATERMARK = "SAMPLE - NOT A REAL DOCUMENT"
PERIODS = {"weekly": 52, "biweekly": 26, "semimonthly": 24, "monthly": 12}
EMPLOYERS = ["Northwind Fabrication LLC", "Bluebird Logistics Inc.", "Cedar Grove Health Partners",
             "Lakeside Software Co.", "Summit Ridge Builders", "Harbor Point Foods",
             "Maple & Finch Retail", "Ironwood Engineering Group", "Silverline Transit Authority",
             "Golden Prairie Schools"]
BANKS = ["First Fictional Bank", "Riverbend Credit Union", "Example Savings & Trust",
         "Placeholder National Bank"]
FIRST = ["Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Avery", "Quinn", "Drew"]
LAST = ["Rivera", "Chen", "Okafor", "Novak", "Haddad", "Larsen", "Mensah", "Ibarra", "Kowalski",
        "Tanaka"]
STATEMENT_START, STATEMENT_END = date(2026, 9, 1), date(2026, 9, 30)


def money(x: float) -> str:
    return f"${x:,.2f}"


class SamplePDF(FPDF):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A fixed timestamp keeps the files byte-identical on every run (fpdf stamps "now").
        self.set_creation_date(datetime(2026, 10, 1, tzinfo=timezone.utc))

    def header(self):
        # Diagonal watermark on every page, drawn first so the content prints over it.
        self.set_font("Helvetica", "B", 34)
        self.set_text_color(225, 225, 225)
        with self.rotation(35, x=self.w / 2, y=self.h / 2):
            self.text(18, self.h / 2 + 10, WATERMARK)
        self.set_text_color(170, 30, 30)
        self.set_font("Helvetica", "B", 9)
        self.set_xy(10, 6)
        self.cell(0, 5, WATERMARK, align="C")
        self.set_text_color(0, 0, 0)
        self.set_xy(10, 16)

    def footer(self):
        self.set_y(-14)
        self.set_font("Helvetica", "", 8)
        self.set_text_color(120, 120, 120)
        self.cell(0, 5, f"{WATERMARK}  |  Page {self.page_no()} of {{nb}}", align="C")


def row(pdf: FPDF, label: str, value: str, bold: bool = False):
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(70, 7, label)
    pdf.set_font("Helvetica", "B" if bold else "", 10)
    pdf.cell(0, 7, value, new_x="LMARGIN", new_y="NEXT")


def pay_stub(path: Path, name: str, employer: str, period: str, gross: float, pay_date: date,
             start: date, end: date, rng: random.Random):
    pdf = SamplePDF()
    pdf.alias_nb_pages()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 9, employer, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 6, "Earnings Statement", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    row(pdf, "Employee", name)
    row(pdf, "Employee ID", f"E{rng.randint(10000, 99999)}")
    row(pdf, "Pay frequency", period.capitalize())
    row(pdf, "Pay period", f"{start:%m/%d/%Y} - {end:%m/%d/%Y}")
    row(pdf, "Pay date", f"{pay_date:%m/%d/%Y}")
    pdf.ln(4)
    federal, state = round(gross * 0.12, 2), round(gross * 0.045, 2)
    social, medicare = round(gross * 0.062, 2), round(gross * 0.0145, 2)
    net = round(gross - federal - state - social - medicare, 2)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, "Earnings", new_x="LMARGIN", new_y="NEXT")
    row(pdf, "Regular pay", money(gross))
    row(pdf, "Gross pay (this period)", money(gross), bold=True)
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, "Deductions", new_x="LMARGIN", new_y="NEXT")
    row(pdf, "Federal income tax", money(federal))
    row(pdf, "State income tax", money(state))
    row(pdf, "Social Security", money(social))
    row(pdf, "Medicare", money(medicare))
    pdf.ln(2)
    row(pdf, "Net pay", money(net), bold=True)
    pdf.output(str(path))
    return net


def bank_statement(path: Path, name: str, bank: str, monthly_income: float, rng: random.Random):
    """Page 1: summary with balances. Page 2: transactions and total deposits."""
    opening = round(rng.uniform(400, 9000), 2)
    deposits = [round(monthly_income / 2, 2), round(monthly_income - round(monthly_income / 2, 2), 2)]
    total_deposits = round(sum(deposits), 2)
    spend = [("Rent / mortgage payment", round(monthly_income * rng.uniform(0.25, 0.35), 2)),
             ("Groceries", round(rng.uniform(250, 700), 2)),
             ("Utilities", round(rng.uniform(90, 260), 2)),
             ("Card payment", round(rng.uniform(100, 900), 2))]
    total_withdrawals = round(sum(v for _, v in spend), 2)
    closing = round(opening + total_deposits - total_withdrawals, 2)

    pdf = SamplePDF()
    pdf.alias_nb_pages()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 9, bank, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 6, "Checking Account Statement", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    row(pdf, "Account holder", name)
    row(pdf, "Account number", f"XXXX-XXXX-{rng.randint(1000, 9999)}")
    row(pdf, "Statement period", f"{STATEMENT_START:%m/%d/%Y} - {STATEMENT_END:%m/%d/%Y}")
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, "Account summary", new_x="LMARGIN", new_y="NEXT")
    row(pdf, "Opening balance", money(opening), bold=True)
    row(pdf, "Closing balance", money(closing), bold=True)
    pdf.set_font("Helvetica", "", 9)
    pdf.ln(3)
    pdf.multi_cell(0, 5, "Transaction details and totals are listed on the next page.")

    pdf.add_page()
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, "Transactions", new_x="LMARGIN", new_y="NEXT")
    days = [STATEMENT_START + timedelta(days=d) for d in (2, 6, 14, 20, 27, 28)]
    lines = [(days[0], "Payroll deposit", deposits[0], True), (days[1], spend[0][0], spend[0][1], False),
             (days[2], spend[1][0], spend[1][1], False), (days[3], spend[2][0], spend[2][1], False),
             (days[4], "Payroll deposit", deposits[1], True), (days[5], spend[3][0], spend[3][1], False)]
    for day, text, amount, is_deposit in lines:
        pdf.set_font("Helvetica", "", 10)
        pdf.cell(30, 7, f"{day:%m/%d/%Y}")
        pdf.cell(100, 7, text)
        pdf.cell(0, 7, ("+" if is_deposit else "-") + money(amount), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    row(pdf, "Total deposits", money(total_deposits), bold=True)
    row(pdf, "Total withdrawals", money(total_withdrawals), bold=True)
    pdf.output(str(path))
    return {"opening_balance": opening, "closing_balance": closing,
            "total_deposits": total_deposits, "total_withdrawals": total_withdrawals}


def period_dates(period: str, pay_date: date) -> tuple[date, date]:
    if period == "weekly":
        return pay_date - timedelta(days=11), pay_date - timedelta(days=5)
    if period == "biweekly":
        return pay_date - timedelta(days=18), pay_date - timedelta(days=5)
    if period == "semimonthly":
        return date(pay_date.year, pay_date.month, 1), date(pay_date.year, pay_date.month, 15)
    return date(pay_date.year, pay_date.month, 1), date(pay_date.year, pay_date.month, 30)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="samples")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--new-seed", type=int, default=2026, help="random seed of S21 onward")
    p.add_argument("--only-new", action="store_true",
                   help="write only S21 onward; the original files are not touched")
    args = p.parse_args()
    out = Path(args.out)
    out = out if out.is_absolute() else PROJECT_ROOT / out
    out.mkdir(parents=True, exist_ok=True)
    engine = read_only_engine()
    if not args.only_new:
        originals(engine, out, args.seed)
    new_samples(engine, out, args.seed, args.new_seed)


def read_only_engine():
    """historical_loans is only read: open loans.db read-only."""
    import os
    import sqlite3

    from dotenv import load_dotenv
    from sqlalchemy import create_engine
    load_dotenv(PROJECT_ROOT / ".env")
    path = Path(os.getenv("DATABASE_URL", "sqlite:///loans.db").replace("sqlite:///", ""))
    path = path if path.is_absolute() else PROJECT_ROOT / path
    return create_engine("sqlite://", creator=lambda: sqlite3.connect(
        f"file:{path.as_posix()}?mode=ro", uri=True))


def originals(engine, out: Path, seed: int):
    """S01 to S20, exactly as in Phase 2 (same seed, same bytes)."""
    rng = random.Random(seed)
    rows = load_historical(engine, clean=True).sample(N_APPLICANTS, random_state=seed)
    planted = set(rng.sample(range(N_APPLICANTS), N_PLANTED))
    key = []
    for i, (_, r) in enumerate(rows.iterrows()):
        sid = f"S{i + 1:02d}"
        name = f"{FIRST[i % 10]} {LAST[(i * 3) % 10]} (sample {sid})"
        income = float(r["person_income"])
        factor = round(rng.uniform(1.2, 1.4), 3) if i in planted else 1.0
        period = rng.choice(list(PERIODS))
        gross = round(income * factor / PERIODS[period], 2)
        pay_date = date(2026, 9, 30) if period in ("semimonthly", "monthly") else date(2026, 9, 25)
        start, end = period_dates(period, pay_date)
        employer, bank = rng.choice(EMPLOYERS), rng.choice(BANKS)

        stub_path, bank_path = out / f"{sid}_pay_stub.pdf", out / f"{sid}_bank_statement.pdf"
        net = pay_stub(stub_path, name, employer, period, gross, pay_date, start, end, rng)
        balances = bank_statement(bank_path, name, bank, round(income / 12, 2), rng)
        key.append({
            "sample_id": sid,
            "historical_loan_id": int(r["id"]),
            "full_name": name,
            "planted_mismatch": i in planted,
            "pay_stub_income_factor": factor,
            "form": {  # application form values, from the historical row
                "person_income": income, "person_emp_exp": int(r["person_emp_exp"]),
                "person_education": r["person_education"],
                "person_home_ownership": r["person_home_ownership"],
                "loan_amnt": float(r["loan_amnt"]), "loan_intent": r["loan_intent"],
                "loan_int_rate": float(r["loan_int_rate"]),
                "loan_percent_income": float(r["loan_percent_income"]),
                "credit_score": int(r["credit_score"]),
                "cb_person_cred_hist_length": float(r["cb_person_cred_hist_length"]),
                "previous_loan_defaults_on_file": r["previous_loan_defaults_on_file"],
            },
            "pay_stub": {
                "file": stub_path.name,
                "fields": {"employer": employer, "pay_period": period, "gross_pay": gross,
                           "pay_date": pay_date.isoformat()},
                "pages": {"employer": 1, "pay_period": 1, "gross_pay": 1, "pay_date": 1},
                "net_pay": net,
                "annual_income": round(gross * PERIODS[period], 2),
            },
            "bank_statement": {
                "file": bank_path.name,
                "fields": {"bank_name": bank, "statement_period_start": STATEMENT_START.isoformat(),
                           "statement_period_end": STATEMENT_END.isoformat(),
                           "opening_balance": balances["opening_balance"],
                           "closing_balance": balances["closing_balance"],
                           "total_deposits": balances["total_deposits"]},
                "pages": {"bank_name": 1, "statement_period_start": 1, "statement_period_end": 1,
                          "opening_balance": 1, "closing_balance": 1, "total_deposits": 2},
            },
        })
    (out / "answer_key.json").write_text(json.dumps(key, indent=2))
    print(f"Wrote {2 * len(key)} PDFs and answer_key.json to {out} "
          f"({N_PLANTED} planted mismatches: {', '.join(k['sample_id'] for k in key if k['planted_mismatch'])}).")


# ------------------------------------------------------------------ S21 onward (Phase 3)

N_NEW = 5
NEW_KEY = "answer_key_new.json"
PERIOD_WORDS_NEW = {"weekly": "Every week", "biweekly": "Every two weeks",
                    "semimonthly": "Twice a month", "monthly": "Once a month"}
NET_SHARE = 0.7585  # take-home pay as a share of gross (the deductions below)
NEW_BANK_PAGES = dict.fromkeys(["bank_name", "statement_period_start", "statement_period_end",
                                "opening_balance", "closing_balance", "total_deposits"], 1)


def paydays(period: str) -> list[date]:
    """Pay dates inside the statement month, so the deposits fit the pay frequency."""
    if period == "weekly":
        return [date(2026, 9, d) for d in (4, 11, 18, 25)]
    if period == "biweekly":
        return [date(2026, 9, d) for d in (11, 25)]
    if period == "semimonthly":
        return [date(2026, 9, 15), date(2026, 9, 30)]
    return [date(2026, 9, 30)]


def pay_stub_new(path: Path, name: str, employer: str, period: str, gross: float, pay_date: date,
                 start: date, end: date, rng: random.Random):
    """Other labels, other order: payment date and schedule first, a two-column earnings table
    (this period, year to date), take-home pay."""
    pdf = SamplePDF()
    pdf.alias_nb_pages()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(0, 10, "PAYSLIP", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    row(pdf, "Payment date:", f"{pay_date:%B} {pay_date.day}, {pay_date.year}")
    row(pdf, "Pay schedule:", PERIOD_WORDS_NEW[period])
    row(pdf, "Covering:", f"{start:%b} {start.day}, {start.year} to {end:%b} {end.day}, {end.year}")
    row(pdf, "Company:", employer)
    row(pdf, "Staff member:", name)
    row(pdf, "Staff number:", f"N-{rng.randint(1000, 9999)}")
    pdf.ln(4)
    periods_so_far = {"weekly": 38, "biweekly": 19, "semimonthly": 18, "monthly": 9}[period]
    federal, state = round(gross * 0.12, 2), round(gross * 0.045, 2)
    social, medicare = round(gross * 0.062, 2), round(gross * 0.0145, 2)
    net = round(gross - federal - state - social - medicare, 2)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(70, 7, "Description")
    pdf.cell(45, 7, "This period")
    pdf.cell(0, 7, "Year to date", new_x="LMARGIN", new_y="NEXT")
    for label, value, bold in (("Basic salary", gross, False), ("Gross earnings", gross, True),
                               ("Income tax (federal)", federal, False),
                               ("Income tax (state)", state, False),
                               ("Social Security", social, False), ("Medicare", medicare, False),
                               ("Take-home pay", net, True)):
        pdf.set_font("Helvetica", "B" if bold else "", 10)
        pdf.cell(70, 7, label)
        pdf.cell(45, 7, money(value))
        pdf.cell(0, 7, money(round(value * periods_so_far, 2)), new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))
    return net


def bank_statement_new(path: Path, name: str, bank: str, deposits: list[tuple[date, float]],
                       deposit_name: str, rng: random.Random):
    """One page: other labels and order, ISO dates in the activity list, deposits naming the
    payer."""
    opening = round(rng.uniform(400, 9000), 2)
    total_in = round(sum(a for _, a in deposits), 2)
    spend = [(date(2026, 9, 2), "Rent payment", round(total_in * rng.uniform(0.3, 0.4), 2)),
             (date(2026, 9, 9), "Supermarket", round(rng.uniform(250, 700), 2)),
             (date(2026, 9, 17), "Electricity and water", round(rng.uniform(90, 260), 2)),
             (date(2026, 9, 26), "Credit card", round(rng.uniform(100, 900), 2))]
    total_out = round(sum(a for _, _, a in spend), 2)
    closing = round(opening + total_in - total_out, 2)
    pdf = SamplePDF()
    pdf.alias_nb_pages()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(0, 10, "Monthly statement", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    row(pdf, "Period:", f"{STATEMENT_START:%B} {STATEMENT_START.day}, {STATEMENT_START.year} to "
                        f"{STATEMENT_END:%B} {STATEMENT_END.day}, {STATEMENT_END.year}")
    row(pdf, "Customer:", name)
    row(pdf, "Bank:", bank)
    row(pdf, "Account:", f"****{rng.randint(1000, 9999)}")
    pdf.ln(3)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, "Summary", new_x="LMARGIN", new_y="NEXT")
    row(pdf, "Beginning balance", money(opening), bold=True)
    row(pdf, "Deposits and credits", money(total_in), bold=True)
    row(pdf, "Withdrawals and debits", money(total_out), bold=True)
    row(pdf, "Ending balance", money(closing), bold=True)
    pdf.ln(3)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, "Activity", new_x="LMARGIN", new_y="NEXT")
    lines = sorted([(d, f"Direct deposit - {deposit_name}", a, True) for d, a in deposits]
                   + [(d, t, a, False) for d, t, a in spend])
    for day, text, amount, is_deposit in lines:
        pdf.set_font("Helvetica", "", 10)
        pdf.cell(30, 7, day.isoformat())
        pdf.cell(100, 7, text)
        pdf.cell(0, 7, ("+" if is_deposit else "-") + money(amount), new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))
    return {"opening_balance": opening, "closing_balance": closing, "total_deposits": total_in}


def photo(pdf_path: Path, out_path: Path, rng: random.Random, angle: float):
    """A photo-like image of page 1: slightly rotated, noise, lower contrast, a little blur."""
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image, ImageEnhance, ImageFilter

    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        img = pdf[0].render(scale=2.0).to_pil().convert("RGB")
    finally:
        pdf.close()
    img = ImageEnhance.Contrast(img).enhance(0.6)
    img = ImageEnhance.Brightness(img).enhance(0.92)
    img = img.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=(214, 210, 200))
    noise = np.random.default_rng(rng.randint(0, 2 ** 31)).normal(0, 9, (img.height, img.width, 1))
    arr = np.clip(np.asarray(img, dtype=np.float32) + noise, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr).filter(ImageFilter.GaussianBlur(0.6))
    if out_path.suffix == ".jpg":
        img.save(out_path, quality=82)
    else:
        img.save(out_path)


def new_samples(engine, out: Path, seed: int, new_seed: int):
    """S21 to S25, from rows the original samples didn't use, with their own seed.
    S21-S23: new layout. S24: original layout, pay stub as a photo (JPEG). S25: original pay
    stub, new one-page statement as a photo (PNG). S23's deposits name another employer."""
    rng = random.Random(new_seed)
    df = load_historical(engine, clean=True)
    used = set(df.sample(N_APPLICANTS, random_state=seed)["id"])
    rows = df[~df["id"].isin(used)].sample(N_NEW, random_state=new_seed)
    key = []
    for j, (_, r) in enumerate(rows.iterrows()):
        sid = f"S{N_APPLICANTS + j + 1:02d}"
        name = f"{FIRST[(j + 3) % 10]} {LAST[(j * 7 + 1) % 10]} (sample {sid})"
        income = float(r["person_income"])
        period = rng.choice(list(PERIODS))
        gross = round(income / PERIODS[period], 2)
        days = paydays(period)
        pay_date = days[-1]
        start, end = period_dates(period, pay_date)
        employer, bank = rng.choice(EMPLOYERS), rng.choice(BANKS)
        planted, deposit_name = [], employer
        if sid == "S23":  # the deposits name another employer
            deposit_name = rng.choice([e for e in EMPLOYERS if e != employer])
            planted.append("EMPLOYER_NAME_INCONSISTENT")
        stub_path = out / f"{sid}_pay_stub.pdf"
        bank_path = out / f"{sid}_bank_statement.pdf"
        deposits = [(d, round(gross * NET_SHARE, 2)) for d in days]
        if j < 3:
            layout = "new"
            net = pay_stub_new(stub_path, name, employer, period, gross, pay_date, start, end, rng)
        else:
            layout = "original pay stub" + (", original statement" if sid == "S24" else ", new statement")
            net = pay_stub(stub_path, name, employer, period, gross, pay_date, start, end, rng)
        if sid == "S24":
            balances = bank_statement(bank_path, name, bank, round(income / 12, 2), rng)
            bank_pages = {"bank_name": 1, "statement_period_start": 1, "statement_period_end": 1,
                          "opening_balance": 1, "closing_balance": 1, "total_deposits": 2}
        else:
            balances = bank_statement_new(bank_path, name, bank, deposits, deposit_name, rng)
            bank_pages = dict(NEW_BANK_PAGES)
        photo_doc = None
        if sid == "S24":  # photo of the pay stub
            photo(stub_path, out / f"{sid}_pay_stub.jpg", rng, angle=1.2)
            stub_path.unlink()
            stub_path, photo_doc = out / f"{sid}_pay_stub.jpg", "pay_stub"
        if sid == "S25":  # photo of the one-page bank statement
            photo(bank_path, out / f"{sid}_bank_statement.png", rng, angle=-1.5)
            bank_path.unlink()
            bank_path, photo_doc = out / f"{sid}_bank_statement.png", "bank_statement"
        key.append({
            "sample_id": sid, "historical_loan_id": int(r["id"]), "full_name": name,
            "planted_mismatch": False, "planted_inconsistencies": planted,
            "pay_stub_income_factor": 1.0, "layout": layout, "photo": photo_doc,
            "form": {
                "person_income": income, "person_emp_exp": int(r["person_emp_exp"]),
                "person_education": r["person_education"],
                "person_home_ownership": r["person_home_ownership"],
                "loan_amnt": float(r["loan_amnt"]), "loan_intent": r["loan_intent"],
                "loan_int_rate": float(r["loan_int_rate"]),
                "loan_percent_income": float(r["loan_percent_income"]),
                "credit_score": int(r["credit_score"]),
                "cb_person_cred_hist_length": float(r["cb_person_cred_hist_length"]),
                "previous_loan_defaults_on_file": r["previous_loan_defaults_on_file"],
            },
            "pay_stub": {"file": stub_path.name,
                         "fields": {"employer": employer, "pay_period": period, "gross_pay": gross,
                                    "pay_date": pay_date.isoformat()},
                         "pages": {"employer": 1, "pay_period": 1, "gross_pay": 1, "pay_date": 1},
                         "net_pay": net, "annual_income": round(gross * PERIODS[period], 2)},
            "bank_statement": {"file": bank_path.name,
                               "fields": {"bank_name": bank,
                                          "statement_period_start": STATEMENT_START.isoformat(),
                                          "statement_period_end": STATEMENT_END.isoformat(),
                                          "opening_balance": balances["opening_balance"],
                                          "closing_balance": balances["closing_balance"],
                                          "total_deposits": balances["total_deposits"]},
                               "pages": bank_pages},
        })
    (out / NEW_KEY).write_text(json.dumps({
        "note": "Samples S21 onward (Phase 3), generated with their own seed; the original "
                "samples and answer_key.json are unchanged.",
        "new_seed": new_seed, "samples": key}, indent=2))
    print(f"Wrote {len(key)} new samples ({', '.join(k['sample_id'] for k in key)}) and {NEW_KEY} "
          f"to {out}.")


if __name__ == "__main__":
    main()
