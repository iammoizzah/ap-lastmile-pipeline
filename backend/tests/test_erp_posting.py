"""
Milestone 4: ERP write-back. Approving posts to the (mock) ERP and creates an expected
payment; transient failures are retried; a lost response never books a duplicate; a
business rejection is not retried; everything is in the audit trail.
"""
import uuid

from app.connectors.erp import ErpInvoiceRequest
from app.connectors.mock_erp import MockErpConnector
from tests.test_review_flow import RECEIPT_OJC, RECEIPT_UNKNOWN, upload


def approve(client, invoice_id, **extra):
    return client.post(f"/review/{invoice_id}/decision", json={"action": "approve", **extra})


def ledger(client):
    return client.get("/erp/mock/documents").json()["items"]


def actions(client, invoice_id):
    return [a["action"] for a in client.get(f"/review/{invoice_id}").json()["audit_trail"]]


def test_approval_posts_to_erp_and_creates_expected_payment(client):
    iid = upload(client, RECEIPT_OJC).json()["invoice_id"]
    r = approve(client, iid)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "posted"
    assert body["erp"]["status"] == "posted" and body["erp"]["attempts"] == 1
    assert body["erp"]["erp_document_id"] == "AP-000001"

    docs = ledger(client)
    assert len(docs) == 1
    assert docs[0]["amount"] == 193.0 and docs[0]["po_number"] == "PO-1001"

    detail = client.get(f"/review/{iid}").json()
    # invoice dated 15/01/2019 + 30 days payment terms
    assert detail["expected_payment"] == {**detail["expected_payment"], "amount": 193.0,
                                          "status": "expected", "expected_date": "2019-02-14"}
    assert detail["erp_posting"]["erp_document_id"] == "AP-000001"


def test_transient_failure_is_retried_and_every_attempt_is_audited(client):
    iid = upload(client, RECEIPT_OJC).json()["invoice_id"]
    client.erp_script.extend(["unavailable", "ok"])
    r = approve(client, iid).json()
    assert r["status"] == "posted" and r["erp"]["attempts"] == 2
    assert actions(client, iid)[-2:] == ["erp_post_attempt_failed", "erp_posted"]
    assert len(ledger(client)) == 1


def test_timeout_after_the_erp_wrote_the_document_does_not_create_a_duplicate(client):
    # The ERP books the invoice, then the response is lost. The retry sends the same
    # idempotency key and gets the original document back.
    iid = upload(client, RECEIPT_OJC).json()["invoice_id"]
    client.erp_script.extend(["timeout_after_write", "ok"])
    r = approve(client, iid).json()
    assert r["status"] == "posted" and r["erp"]["attempts"] == 2
    assert len(ledger(client)) == 1
    posted = client.get(f"/review/{iid}").json()["audit_trail"][-1]
    assert posted["action"] == "erp_posted" and posted["after"]["replayed"] is True


def test_erp_outage_leaves_decision_standing_and_manual_retry_posts_once(client):
    iid = upload(client, RECEIPT_OJC).json()["invoice_id"]
    client.erp_script.extend(["unavailable"] * 3)
    r = approve(client, iid).json()
    assert r["status"] == "post_failed" and r["erp"]["attempts"] == 3
    assert "503" in r["erp"]["last_error"]
    assert ledger(client) == []
    assert client.get("/review/queue?status=post_failed").json()["count"] == 1
    # the approval itself is on the record even though posting failed
    assert "invoice_approve" in actions(client, iid)

    retry = client.post(f"/erp/invoices/{iid}/post").json()
    assert retry["status"] == "posted" and retry["erp"]["attempts"] == 4
    assert len(ledger(client)) == 1


def test_business_rejection_is_not_retried(client):
    iid = upload(client, RECEIPT_OJC).json()["invoice_id"]
    client.erp_script.extend(["reject", "ok"])
    r = approve(client, iid).json()
    assert r["status"] == "post_failed" and r["erp"]["attempts"] == 1
    assert "period is closed" in r["erp"]["last_error"]
    assert client.erp_script == ["ok"]  # the second outcome was never used


def test_reposting_a_posted_invoice_is_a_no_op(client):
    iid = upload(client, RECEIPT_OJC).json()["invoice_id"]
    approve(client, iid)
    again = client.post(f"/erp/invoices/{iid}/post")
    assert again.status_code == 200
    assert again.json()["already_posted"] is True and again.json()["erp"]["attempts"] == 1
    assert len(ledger(client)) == 1
    assert len(client.get("/erp/expected-payments").json()["items"]) == 1


def test_only_approved_invoices_can_be_posted(client):
    pending = upload(client, RECEIPT_OJC).json()["invoice_id"]
    assert client.post(f"/erp/invoices/{pending}/post").status_code == 409

    rejected = upload(client, RECEIPT_UNKNOWN).json()["invoice_id"]
    client.post(f"/review/{rejected}/decision", json={"action": "reject", "reason": "not ours"})
    assert client.post(f"/erp/invoices/{rejected}/post").status_code == 409
    assert ledger(client) == [] and client.get("/erp/postings").json()["count"] == 0


def test_mock_erp_honours_idempotency_keys_directly(client):
    erp = MockErpConnector(client.Session)
    req = ErpInvoiceRequest(tenant_id=str(uuid.uuid4()), idempotency_key="k1", source_invoice_id="i1",
                            vendor_name="ACME", amount=10.0)
    first, second = erp.post_invoice(req), erp.post_invoice(req)
    assert first.document_id == second.document_id
    assert (first.replayed, second.replayed) == (False, True)
