"""Bank statement parsing: the formats differ per bank, the parser should not care."""
import pytest

from app.services.bank_csv import parse_amount, parse_statement


@pytest.mark.parametrize("text,expected", [
    ("193.00", 193.0), ("RM 1,234.50", 1234.5), ("(12.00)", -12.0), ("12.00 DR", -12.0),
    ("-45.10", -45.1), ("45.10-", -45.1), ("MYR 7.40 CR", 7.4), ("", None), ("-", None),
])
def test_amount_formats(text, expected):
    assert parse_amount(text) == expected


def test_preamble_semicolons_and_debit_credit_columns():
    csv = (b"Account: 1234\nStatement period: Feb 2019\n\n"
           b"Posting Date;Transaction Description;Reference;Withdrawals;Deposits;Balance\n"
           b";OPENING BALANCE;;;;1,000.00\n"
           b"16/02/2019;IBG TRF OJCMARKETIN;AP-000001;RM 193.00;;807.00\n"
           b"17/02/2019;SALARY CREDIT;;;\"5,000.00\";5,807.00\n"
           b";CLOSING BALANCE;;;;5,807.00\n")
    r = parse_statement(csv)
    assert r.errors == []
    assert [(t.txn_date.day, t.amount, t.reference) for t in r.transactions] == [
        (16, -193.0, "AP-000001"), (17, 5000.0, "")]


def test_signed_amount_column_with_bom_and_iso_dates():
    r = parse_statement("﻿Date,Description,Amount\n2019-02-16,Payment ACME,-50.00\n".encode())
    assert r.transactions[0].amount == -50.0 and r.transactions[0].txn_date.month == 2


def test_tenant_mapping_for_unusual_headers_and_positive_outflows():
    csv = b"Tarikh,Butiran,Jumlah\n16/02/2019,BAYARAN ACME,50.00\n"
    mapping = {"date": "Tarikh", "description": "Butiran", "amount": "Jumlah", "outflows_positive": True}
    assert parse_statement(csv).errors[0]["row"] == 0  # cannot guess Malay headers
    r = parse_statement(csv, mapping)
    assert r.transactions[0].amount == -50.0 and r.transactions[0].description == "BAYARAN ACME"


def test_bad_rows_are_reported_not_fatal():
    r = parse_statement(b"Date,Description,Amount\n16/02/2019,ok,-1.00\nnot a date,x,-2\n17/02/2019,y,abc\n")
    assert len(r.transactions) == 1
    assert [e["row"] for e in r.errors] == [3, 4]
