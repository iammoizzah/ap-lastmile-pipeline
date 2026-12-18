"""
Milestone 5 end to end through the API: approve an invoice (posts to the mock ERP and
creates an expected payment), upload a messy statement, review the suggestion, confirm it.
"""
from tests.test_review_flow import RECEIPT_OJC, upload

STATEMENT = (
    "Account: 1234\n\n"
    "Posting Date,Transaction Description,Reference,Withdrawals,Deposits\n"
    "16/02/2019,IBG TRF OJCMARKETIN,,RM 194.00,\n"          # +1.00 fee, truncated vendor, no ref
    "17/02/2019,CUSTOMER RECEIPT,INV123,,500.00\n"          # money in: never a vendor payment
    "18/02/2019,SERVICE CHARGE,,10.60,\n"                   # unrelated outflow
)


def post_invoice(client):
    iid = upload(client, RECEIPT_OJC).json()["invoice_id"]
    assert client.post(f"/review/{iid}/decision", json={"action": "approve"}).json()["status"] == "posted"
    return iid


def send(client, text=STATEMENT, name="feb.csv"):
    return client.post("/reconcile/statements", files={"file": (name, text.encode(), "text/csv")})


def test_statement_upload_suggests_a_match_with_reasons(client):
    post_invoice(client)
    r = send(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["inserted"], body["suggestions_created"], body["auto_confirmed"]) == (3, 1, 0)

    view = client.get("/reconcile").json()
    s = view["suggestions"][0]
    assert s["transaction"]["amount"] == -194.0 and s["payment"]["amount"] == 193.0
    assert s["amount_difference"] == 1.0 and "fee tolerance" in s["reason"]
    assert view["summary"]["unmatched_transactions"] == 2  # the receipt and the service charge


def test_confirming_updates_transaction_payment_and_invoice_with_audit(client):
    iid = post_invoice(client)
    send(client)
    match_id = client.get("/reconcile").json()["suggestions"][0]["id"]
    r = client.post(f"/reconcile/matches/{match_id}/decision", json={"action": "confirm", "reviewer": "carol"})
    assert r.status_code == 200 and r.json()["status"] == "confirmed"

    view = client.get("/reconcile").json()
    assert view["summary"]["confirmed"] == 1 and view["summary"]["suggested"] == 0
    assert view["confirmed"][0]["transaction"]["status"] == "matched"
    assert view["confirmed"][0]["payment"]["status"] == "matched"

    detail = client.get(f"/review/{iid}").json()
    assert detail["status"] == "paid" and detail["expected_payment"]["status"] == "matched"
    last = detail["audit_trail"][-1]
    assert last["action"] == "payment_reconciled" and last["actor"] == "reviewer:carol"
    assert last["before"]["invoice"]["status"] == "posted" and last["after"]["invoice"]["status"] == "paid"

    again = client.post(f"/reconcile/matches/{match_id}/decision", json={"action": "confirm"})
    assert again.status_code == 409


def test_reuploading_the_same_statement_adds_nothing(client):
    post_invoice(client)
    send(client)
    second = send(client, name="feb-again.csv").json()
    assert (second["inserted"], second["duplicates_skipped"], second["suggestions_created"]) == (0, 3, 0)


def test_rejecting_needs_a_reason_and_frees_the_transaction(client):
    post_invoice(client)
    send(client)
    match_id = client.get("/reconcile").json()["suggestions"][0]["id"]
    assert client.post(f"/reconcile/matches/{match_id}/decision", json={"action": "reject"}).status_code == 422
    client.post(f"/reconcile/matches/{match_id}/decision", json={"action": "reject", "reason": "wrong vendor"})
    view = client.get("/reconcile").json()
    assert view["summary"]["suggested"] == 0 and view["summary"]["unmatched_transactions"] == 3
    assert client.post("/reconcile/run").json()["suggestions_created"] == 0  # not suggested again


def test_manual_match_for_what_the_matcher_missed(client):
    iid = post_invoice(client)
    # paid 25 days late with a bigger fee and no recognisable text: outside the matcher's rules
    send(client, "Date,Description,Amount\n11/03/2019,TT REMIT 88213,-194.50\n")
    view = client.get("/reconcile").json()
    assert view["summary"]["suggested"] == 0
    txn_id = view["unmatched_transactions"][0]["id"]
    pay_id = view["outstanding_payments"][0]["id"]
    assert view["outstanding_payments"][0]["overdue"] is True

    no_reason = client.post(f"/reconcile/transactions/{txn_id}/match", json={"expected_payment_id": pay_id, "reason": " "})
    assert no_reason.status_code == 422
    ok = client.post(f"/reconcile/transactions/{txn_id}/match",
                     json={"expected_payment_id": pay_id, "reason": "Remittance advice from vendor confirms it"})
    assert ok.status_code == 200
    assert client.get(f"/review/{iid}").json()["status"] == "paid"


def test_tenant_can_opt_in_to_auto_confirm(client):
    from app.models.models import Tenant
    with client.Session() as db:
        t = db.query(Tenant).first()
        t.config = {**t.config, "recon_auto_confirm_min_confidence": 0.95}
        db.commit()
    iid = post_invoice(client)
    erp_doc = client.get(f"/review/{iid}").json()["erp_posting"]["erp_document_id"]
    r = send(client, f"Date,Description,Reference,Amount\n14/02/2019,IBG OJC,{erp_doc},-193.00\n").json()
    assert r["auto_confirmed"] == 1
    trail = client.get(f"/review/{iid}").json()["audit_trail"]
    assert trail[-1]["actor"] == "system:auto-confirm"


def test_rejects_non_csv_and_unreadable_statements(client):
    assert client.post("/reconcile/statements", files={"file": ("x.pdf", b"%PDF", "application/pdf")}).status_code == 415
    assert send(client, "hello,world\n1,2\n").status_code == 422
