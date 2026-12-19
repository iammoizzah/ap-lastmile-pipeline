"""Milestone 6: the dashboard numbers come from real pipeline activity and are not flattering."""
from app.models.models import Invoice, Tenant
from tests.test_review_flow import RECEIPT_OJC, RECEIPT_OJC_WRONG_TOTAL, RECEIPT_UNKNOWN, upload


def set_config(client, **extra):
    with client.Session() as db:
        t = db.query(Tenant).first()
        t.config = {**t.config, **extra}
        db.commit()


def decide(client, iid, **body):
    r = client.post(f"/review/{iid}/decision", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_empty_tenant_has_no_rates_rather_than_zero_rates(client):
    m = client.get("/metrics").json()
    assert m["invoices"]["total"] == 0
    assert m["routing"]["fast_track_rate"] is None and m["review"]["human_override_rate"] is None
    assert m["cycle_time"]["average_seconds"] is None and m["reconciliation"]["match_rate"] is None
    assert m["savings"]["estimated_saving"] == 0


def test_metrics_follow_invoices_from_upload_to_paid(client):
    clean = upload(client, RECEIPT_OJC).json()["invoice_id"]
    wrong = upload(client, RECEIPT_OJC_WRONG_TOTAL).json()["invoice_id"]
    unknown = upload(client, RECEIPT_UNKNOWN).json()["invoice_id"]
    upload(client, ("ANOTHER TRADING", "03/02/2019", "12.00"))  # stays in the queue
    client.erp_script.extend(["timeout_after_write", "ok"])
    decide(client, clean, action="approve")
    decide(client, wrong, action="edit", edited_fields={"total": "200.00"}, reason="read it again")
    decide(client, unknown, action="reject", reason="not ours")
    client.post("/reconcile/statements", files={"file": (
        "s.csv", b"Date,Description,Reference,Amount\n14/02/2019,IBG,AP-000001,-193.00\n", "text/csv")})
    match = client.get("/reconcile").json()["suggestions"][0]["id"]
    client.post(f"/reconcile/matches/{match}/decision", json={"action": "confirm"})

    m = client.get("/metrics").json()
    assert [s["count"] for s in m["invoices"]["stages"]] == [4, 2, 2, 1]
    assert (m["routing"]["fast_track"], m["routing"]["review"]) == (1, 3)
    assert (m["review"]["approved_unchanged"], m["review"]["corrected"], m["review"]["rejected"]) == (1, 1, 1)
    assert m["review"]["human_override_rate"] == round(2 / 3, 4)
    assert (m["erp"]["posted"], m["erp"]["attempts"], m["erp"]["posted_first_try"]) == (2, 3, 1)
    assert m["erp"]["duplicates_prevented"] == 1
    assert m["cycle_time"]["invoices"] == 2 and m["cycle_time"]["average_seconds"] >= 0
    assert m["reconciliation"]["match_rate"] == 0.5
    assert m["reconciliation"]["suggestion_acceptance_rate"] == 1.0


def test_savings_count_only_untouched_fast_track_invoices(client):
    fast = upload(client, RECEIPT_OJC).json()["invoice_id"]
    decide(client, fast, action="approve")
    reviewed = upload(client, RECEIPT_UNKNOWN).json()["invoice_id"]
    decide(client, reviewed, action="approve", reason="new supplier")
    s = client.get("/metrics").json()["savings"]
    assert s["qualifying_invoices"] == 1 and s["estimated_saving"] == 7.0  # 10 manual - 3 automated


def test_auto_approved_invoice_is_posted_to_the_erp(client):
    set_config(client, auto_approve_enabled=True)
    body = upload(client, RECEIPT_OJC).json()
    assert body["route"] == "fast_track" and body["status"] == "posted"
    assert client.get("/erp/mock/documents").json()["count"] == 1


def test_images_can_live_in_the_database(client, monkeypatch, tmp_path):
    monkeypatch.setenv("FILE_STORAGE", "database")
    iid = upload(client, RECEIPT_OJC).json()["invoice_id"]
    with client.Session() as db:
        assert db.query(Invoice).first().source_file_url.startswith("db:")
    assert list(tmp_path.glob("*.png")) == []  # nothing left on disk
    r = client.get(f"/invoices/{iid}/file")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


def test_a_file_that_is_not_an_image_is_refused(client, tmp_path):
    client.texts["current"] = RECEIPT_OJC
    r = client.post("/invoices/upload", files={"file": ("x.png", b"<script>alert(1)</script>", "image/png")})
    assert r.status_code == 422 and list(tmp_path.glob("*.png")) == []


def test_demo_helpers_exist_only_in_demo_mode(client, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    assert client.get("/demo/status").json() == {"demo": False}
    assert client.get("/demo/receipt").status_code == 404
    monkeypatch.setenv("DEMO_MODE", "true")
    r = client.get("/demo/receipt")
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    assert client.get("/demo/statement").status_code == 409  # nothing posted yet
    decide(client, upload(client, RECEIPT_OJC).json()["invoice_id"], action="approve")
    assert b"Posting Date" in client.get("/demo/statement").content


def test_public_demo_caps_stored_invoices(client, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("DEMO_MAX_INVOICES", "1")
    assert upload(client, RECEIPT_OJC).status_code == 200
    assert upload(client, RECEIPT_UNKNOWN).status_code == 429
