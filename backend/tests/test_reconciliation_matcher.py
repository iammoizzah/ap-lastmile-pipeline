"""Reconciliation matcher rules, without a database."""
from datetime import date

from app.services.reconciliation import DEFAULT_RECON_CONFIG, is_overdue, score_pair, suggest_matches

CFG = dict(DEFAULT_RECON_CONFIG)
PAY = {"id": "p1", "amount": 193.0, "expected_date": date(2019, 2, 14),
       "vendor_name": "OJC MARKETING SDN BHD", "po_number": "PO-1001", "erp_document_id": "AP-000001"}


def txn(amount, day=14, text="", tid="t1"):
    return {"id": tid, "amount": amount, "date": date(2019, 2, day), "text": text}


def test_exact_amount_date_and_reference_is_near_certain():
    s = score_pair(txn(-193.0, text="IBG AP-000001"), PAY, CFG)
    assert s.confidence == 1.0 and "ERP document AP-000001" in s.reason


def test_fee_within_tolerance_is_accepted_and_explained():
    s = score_pair(txn(-194.0, day=16, text="IBG TRF OJCMARKETIN"), PAY, CFG)
    assert s is not None and s.amount_difference == 1.0
    assert "within the 2.00 fee tolerance" in s.reason and "start of vendor name" in s.reason


def test_amount_outside_fee_tolerance_is_never_matched():
    assert score_pair(txn(-210.0, text="AP-000001"), PAY, CFG) is None


def test_money_coming_in_is_never_a_vendor_payment():
    assert score_pair(txn(193.0, text="AP-000001"), PAY, CFG) is None


def test_truncated_po_reference_counts():
    s = score_pair(txn(-193.0, text="GIRO PO100"), PAY, CFG)
    assert "start of PO PO-1001" in s.reason


def test_date_outside_window_scores_lower_and_says_why():
    near = score_pair(txn(-193.0, day=15), PAY, CFG)
    far = score_pair(txn(-193.0, day=28), PAY, CFG)
    assert far.confidence < near.confidence and "outside the 10-day window" in far.reason


def test_one_to_one_and_double_payment_leaves_the_second_unmatched():
    txns = [txn(-193.0, day=15, text="AP-000001", tid="first"),
            txn(-193.0, day=19, text="AP-000001", tid="second")]
    out = suggest_matches(txns, [PAY], CFG)
    assert [(s.transaction_id, s.payment_id) for s in out] == [("first", "p1")]


def test_near_equal_alternatives_are_marked_ambiguous():
    p2 = {**PAY, "id": "p2", "po_number": "PO-2002", "erp_document_id": "AP-000002"}
    out = suggest_matches([txn(-193.0, text="IBG OJCMARKETING")], [PAY, p2], CFG)
    assert len(out) == 1 and out[0].ambiguous and "ambiguous" in out[0].reason


def test_rejected_pairs_are_not_suggested_again():
    out = suggest_matches([txn(-193.0, text="AP-000001")], [PAY], CFG, frozenset({("t1", "p1")}))
    assert out == []


def test_overdue_is_measured_from_the_latest_bank_date():
    assert is_overdue(date(2019, 2, 14), date(2019, 2, 20), CFG) is False
    assert is_overdue(date(2019, 2, 14), date(2019, 3, 1), CFG) is True
