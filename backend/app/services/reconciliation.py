"""
Reconciliation matcher: pairs bank transactions (money that actually left the account)
with expected payments (what the books say we owe, created when an invoice was posted).

Pure functions over plain dicts, like matching.py, so the rules are unit-testable without
a database. Bank data is messy in predictable ways, and each rule tolerates one of them:

  amount     a fee can be added to or deducted from the transfer, so a difference up to
             max(recon_fee_tolerance_abs, recon_fee_tolerance_pct % of the amount) is allowed
  date       payment runs drift from the due date, so anything within
             recon_date_window_days of the expected date counts, closer scores higher
  reference  banks truncate and mangle text, so we look for the ERP document number or PO
             number (ignoring punctuation), then for the start of the vendor's name

Every suggestion carries a confidence and a plain-English reason. Matches are one-to-one:
the strongest pairs are assigned first, and a pair whose transaction or payment had a
near-equal alternative is marked ambiguous so the reviewer looks twice.
"""
import re
from dataclasses import dataclass
from datetime import date
from typing import Optional

from app.services.matching import normalize_name

DEFAULT_RECON_CONFIG = {
    "recon_fee_tolerance_abs": 2.00,
    "recon_fee_tolerance_pct": 1.0,
    "recon_date_window_days": 10,
    "recon_min_confidence": 0.55,
    "recon_auto_confirm_min_confidence": None,  # e.g. 0.95 to auto-confirm; off by default
}
WEIGHTS = {"amount": 0.5, "date": 0.2, "reference": 0.3}
AMBIGUITY_MARGIN = 0.05


@dataclass
class Suggestion:
    transaction_id: str
    payment_id: str
    confidence: float
    reason: str
    amount_difference: float
    ambiguous: bool = False


def _compact(text: Optional[str]) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def _reference_score(txn_text: str, payment: dict) -> tuple[float, str]:
    hay = _compact(txn_text)
    if not hay:
        return 0.0, "no description or reference on the bank line"
    for label, ref in (("ERP document", payment.get("erp_document_id")),
                       ("PO", payment.get("po_number"))):
        c = _compact(ref)
        if c and c in hay:
            return 1.0, f"bank text contains {label} {ref}"
    po = _compact(payment.get("po_number"))
    if len(po) >= 6:
        for k in range(len(po) - 1, 4, -1):  # truncated PO number, e.g. "PO100" for PO-1001
            if po[:k] in hay and not po[:k].isalpha():
                return 0.7, f"bank text contains the start of PO {payment['po_number']} ({po[:k]})"
    vendor = _compact(normalize_name(payment.get("vendor_name")))
    best = 0
    for k in range(min(len(vendor), 20), 4, -1):  # longest start of the vendor name present
        if vendor[:k] in hay:
            best = k
            break
    if best:
        score = min(1.0, 0.5 + best / 20)
        return round(score * 0.9, 3), (f"bank text contains '{vendor[:best]}', the start of vendor "
                                       f"name {payment.get('vendor_name')!r}")
    return 0.0, "no PO, ERP document or vendor name found in the bank text"


def score_pair(txn: dict, payment: dict, cfg: dict) -> Optional[Suggestion]:
    """Score one bank transaction against one expected payment, or None if impossible."""
    if txn["amount"] >= 0:
        return None  # money in: cannot be a payment to a vendor
    paid = round(-txn["amount"], 2)
    expected = round(payment["amount"], 2)
    diff = round(paid - expected, 2)
    tolerance = max(cfg["recon_fee_tolerance_abs"], expected * cfg["recon_fee_tolerance_pct"] / 100)
    if abs(diff) > tolerance:
        return None
    if abs(diff) < 0.005:
        amount_score, amount_why = 1.0, f"amount {paid:,.2f} matches exactly"
    else:
        amount_score = 1.0 - 0.5 * abs(diff) / tolerance
        amount_why = (f"amount {paid:,.2f} is {abs(diff):,.2f} {'more' if diff > 0 else 'less'} than "
                      f"expected {expected:,.2f} (within the {tolerance:,.2f} fee tolerance)")

    window = cfg["recon_date_window_days"]
    days = (txn["date"] - payment["expected_date"]).days if payment.get("expected_date") else None
    if days is None:
        date_score, date_why = 0.5, "no expected date"
    elif abs(days) <= window:
        date_score = 1.0 - 0.6 * abs(days) / window
        date_why = ("paid on the expected date" if days == 0 else
                    f"paid {abs(days)} day{'s' if abs(days) != 1 else ''} "
                    f"{'after' if days > 0 else 'before'} the expected date")
    else:
        date_score = 0.0
        date_why = f"paid {abs(days)} days {'after' if days > 0 else 'before'} the expected date " \
                   f"(outside the {window}-day window)"

    ref_score, ref_why = _reference_score(txn.get("text", ""), payment)
    confidence = round(WEIGHTS["amount"] * amount_score + WEIGHTS["date"] * date_score
                       + WEIGHTS["reference"] * ref_score, 3)
    return Suggestion(txn["id"], payment["id"], confidence,
                      "; ".join([amount_why, date_why, ref_why]), diff)


def suggest_matches(transactions: list, payments: list, cfg: dict,
                    excluded_pairs: frozenset = frozenset()) -> list:
    """One-to-one suggestions above `recon_min_confidence`, strongest pairs first.
    `excluded_pairs` holds (transaction_id, payment_id) pairs a reviewer already rejected."""
    cfg = {**DEFAULT_RECON_CONFIG, **cfg}
    pairs = []
    for t in transactions:
        for p in payments:
            if (t["id"], p["id"]) in excluded_pairs:
                continue
            s = score_pair(t, p, cfg)
            if s and s.confidence >= cfg["recon_min_confidence"]:
                pairs.append(s)
    pairs.sort(key=lambda s: -s.confidence)

    used_t, used_p, chosen = set(), set(), []
    for s in pairs:
        if s.transaction_id in used_t or s.payment_id in used_p:
            continue
        rivals = [o for o in pairs if o is not s
                  and (o.transaction_id == s.transaction_id or o.payment_id == s.payment_id)
                  and s.confidence - o.confidence <= AMBIGUITY_MARGIN]
        if rivals:
            s.ambiguous = True
            s.reason += f"; ambiguous: {len(rivals)} other pairing(s) scored within " \
                        f"{AMBIGUITY_MARGIN:.2f}, check before confirming"
        used_t.add(s.transaction_id)
        used_p.add(s.payment_id)
        chosen.append(s)
    return chosen


def is_overdue(expected_date: Optional[date], as_of: date, cfg: dict) -> bool:
    cfg = {**DEFAULT_RECON_CONFIG, **cfg}
    return bool(expected_date) and (as_of - expected_date).days > cfg["recon_date_window_days"]
