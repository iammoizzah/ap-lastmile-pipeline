"""
Bank statement CSV parser.

Every bank exports differently: preamble lines before the header, semicolons instead of
commas, one signed Amount column or separate Debit/Credit columns, "RM 1,234.50",
"(12.00)", "12.00 DR", day-first dates, closing-balance rows. Rather than one parser per
bank, the column mapping is per-tenant config (`bank_csv` in the tenant config), with
auto-detection of common header names as the fallback. Onboarding a new customer's bank
is then a config change, not a code change.

Output amounts are signed: negative means money left our account.
"""
import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

HEADER_SYNONYMS = {
    "date": ["date", "txn date", "transaction date", "posting date", "value date", "trans date"],
    "description": ["description", "transaction description", "details", "narrative",
                    "particulars", "transaction details"],
    "reference": ["reference", "ref", "ref no", "reference no", "cheque/ref", "payment reference"],
    "amount": ["amount", "amount (rm)", "amount (myr)", "transaction amount"],
    "debit": ["debit", "debits", "withdrawal", "withdrawals", "money out", "dr", "debit amount"],
    "credit": ["credit", "credits", "deposit", "deposits", "money in", "cr", "credit amount"],
}
DATE_FORMATS = ["%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%d/%m/%y", "%d-%m-%y",
                "%d %b %Y", "%d-%b-%Y", "%d-%b-%y", "%d %B %Y", "%Y/%m/%d"]
SUMMARY_ROW = re.compile(r"OPENING BALANCE|CLOSING BALANCE|BALANCE B/F|BALANCE C/F|^TOTAL", re.I)


@dataclass
class ParsedTransaction:
    row_number: int
    txn_date: datetime
    amount: float
    description: str
    reference: str
    raw: dict


@dataclass
class StatementParse:
    transactions: list = field(default_factory=list)
    errors: list = field(default_factory=list)  # [{"row": n, "error": "..."}]
    columns: dict = field(default_factory=dict)  # role -> header actually used
    rows_read: int = 0


def parse_amount(text: Optional[str]) -> Optional[float]:
    """'RM 1,234.50' -> 1234.5, '(12.00)' -> -12.0, '12.00 DR' -> -12.0, '' -> None."""
    if text is None:
        return None
    s = str(text).strip().upper()
    if not s or s in {"-", "--"}:
        return None
    negative = s.startswith("(") and s.endswith(")") or s.endswith("DR") or s.startswith("-") \
        or s.endswith("-")
    s = re.sub(r"\b(RM|MYR|USD|SGD)\b|[$()]|\bDR\b|\bCR\b", "", s)
    s = s.replace(",", "").replace(" ", "").strip("-+")
    if not s:
        return None
    value = float(s)  # raises ValueError for garbage, reported as a row error
    return -value if negative else value


def parse_bank_date(text: str, fmt: Optional[str] = None) -> datetime:
    s = (text or "").strip()
    for f in ([fmt] if fmt else DATE_FORMATS):
        try:
            return datetime.strptime(s, f)
        except ValueError:
            continue
    raise ValueError(f"unrecognised date {s!r}")


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", (h or "").replace("﻿", "").strip().lower())


def _resolve_columns(header: list, mapping: dict) -> dict:
    normalized = {_norm(h): h for h in header if h}
    cols = {}
    for role, synonyms in HEADER_SYNONYMS.items():
        wanted = mapping.get(role)
        if wanted:
            if _norm(wanted) in normalized:
                cols[role] = normalized[_norm(wanted)]
            continue
        for syn in synonyms:
            if syn in normalized:
                cols[role] = normalized[syn]
                break
    return cols


def _usable(cols: dict) -> bool:
    return "date" in cols and ("amount" in cols or "debit" in cols or "credit" in cols)


def parse_statement(content: bytes, mapping: Optional[dict] = None) -> StatementParse:
    mapping = mapping or {}
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    sample = text[:4096]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))

    result = StatementParse()
    # Skip any preamble (account number, statement period ...) until a usable header row.
    header_idx = next((i for i, r in enumerate(rows) if _usable(_resolve_columns(r, mapping))), None)
    if header_idx is None:
        result.errors.append({"row": 0, "error": "No header row with a date column and an "
                                                 "amount (or debit/credit) column was found. "
                                                 "Set bank_csv column names in the tenant config."})
        return result
    header = rows[header_idx]
    cols = _resolve_columns(header, mapping)
    result.columns = cols
    outflows_positive = bool(mapping.get("outflows_positive", False))

    for n, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if not any(c.strip() for c in row):
            continue
        record = {h: (row[i].strip() if i < len(row) else "") for i, h in enumerate(header) if h}
        description = record.get(cols.get("description", ""), "")
        reference = record.get(cols.get("reference", ""), "")
        date_text = record.get(cols["date"], "")
        if SUMMARY_ROW.search(description) or (not date_text and SUMMARY_ROW.search(" ".join(row))):
            continue
        result.rows_read += 1
        try:
            txn_date = parse_bank_date(date_text, mapping.get("date_format"))
            if "amount" in cols:
                amount = parse_amount(record.get(cols["amount"]))
                if amount is not None and outflows_positive:
                    amount = -amount
            else:
                debit = parse_amount(record.get(cols.get("debit", ""))) if "debit" in cols else None
                credit = parse_amount(record.get(cols.get("credit", ""))) if "credit" in cols else None
                amount = None
                if debit:
                    amount = -abs(debit)
                elif credit:
                    amount = abs(credit)
            if amount is None:
                raise ValueError("no amount")
        except ValueError as e:
            result.errors.append({"row": n, "error": str(e)})
            continue
        result.transactions.append(ParsedTransaction(
            row_number=n, txn_date=txn_date, amount=round(amount, 2),
            description=description, reference=reference, raw=record))
    return result
