# AP Last-Mile Pipeline
![alt text](image.png)
An integration layer that makes AI safe to use inside real accounts payable workflows. It extracts invoice data with OCR, scores its own confidence, routes uncertain items to a human reviewer, writes only approved results to a mock ERP, and reconciles payments against bank statements, with an audit log of every decision.

**Why it exists:**
manual invoice processing costs an estimated $10-15 per invoice and ~17 days of cycle time. The model reading the invoice is the easy part. The hard part is the last mile: governance, legacy-system write-back, and per-customer configuration.

Built as a portfolio project demonstrating Forward Deployed Engineering skills: bridging demo-grade AI with the messy, governed reality of enterprise workflows.

See [`docs/MVP_SPEC.md`](docs/MVP_SPEC.md) for the full spec: user stories, data model, architecture, milestones, and metrics.

## Architecture

```mermaid
flowchart LR
    subgraph intake["1 · Intake and extraction"]
        U["Receipt / invoice<br/>image upload"] --> OCR["Tesseract OCR<br/>(psm 6)"]
        OCR --> EX["Rule-based parser<br/>company · date · total<br/>value + confidence + reason"]
    end

    subgraph check["2 · Check against the system of record"]
        EX --> M["Matching<br/>fuzzy vendor · closest open PO<br/>duplicates · date sanity"]
        VM[("Vendor master<br/>+ purchase orders")] --> M
        M --> R{"Route"}
    end

    subgraph human["3 · Human in the loop"]
        R -- "flags or low confidence" --> Q["Review queue<br/>riskiest first"]
        R -- "clean + confident" --> Q
        Q --> D{"Reviewer<br/>approve · edit · reject"}
    end

    subgraph erp["4 · ERP write-back"]
        D -- "approve / edit" --> P["Posting service<br/>idempotency key · retries<br/>with backoff"]
        P --> C[["ErpConnector interface"]]
        C --> MOCK[("Mock ERP ledger<br/>(swap for SAP / NetSuite)")]
        P --> EP[("Expected payment<br/>invoice date + terms")]
        P -- "ERP down / rejected" --> F["post_failed<br/>manual retry"]
        F --> P
    end

    subgraph recon["5 · Bank reconciliation"]
        CSV["Bank statement CSV<br/>(any bank, mapped per tenant)"] --> PARSE["Parser<br/>dedupes re-uploads"]
        PARSE --> RM["Matcher<br/>amount ± fee · date window<br/>ERP doc / PO / vendor in text"]
        EP --> RM
        RM --> RQ{"Reviewer<br/>confirm · reject · manual match"}
        RQ -- "confirm" --> PAID["Invoice paid<br/>payment matched"]
        RM -- "no match" --> UN["Unexplained bank lines<br/>+ overdue payments"]
    end

    AUD[("Audit log<br/>append-only<br/>actor · before · after")]
    EX -.-> AUD
    M -.-> AUD
    D -.-> AUD
    P -.-> AUD
    RQ -.-> AUD
    AUD --> MET["6 · Metrics dashboard"]
```

Every arrow into the audit log is written in the same transaction as the change it describes. The ERP is the one external system, so the posting service commits each attempt as it happens and never holds a database transaction open across the network call.

| Layer | Where | What it guarantees |
|---|---|---|
| Extraction | `backend/app/services/extraction.py`, `ocr.py` | Every field has a value, a confidence and a plain-English reason. Totals are voted on by independent evidence (TOTAL lines, cash minus change, rounding), and conflicting evidence lowers confidence. |
| Matching and routing | `backend/app/services/matching.py`, `pipeline.py` | Extraction is checked against a second source of truth (vendor master, POs, earlier invoices). Nothing auto-approves unless the tenant opts in. |
| Review | `backend/app/routes/review.py`, `frontend/` | Rejections need a reason, overriding a high-severity flag needs a written reason, and a decision can't be made twice. |
| ERP write-back | `backend/app/services/posting.py`, `backend/app/connectors/` | Same idempotency key on every attempt, so a lost response can't book an invoice twice. Transient errors are retried; business rejections are not. |
| Reconciliation | `backend/app/services/bank_csv.py`, `reconciliation.py`, `reconcile_pipeline.py` | Any bank's CSV layout is a tenant config, not code. Every suggested match states its amount, date and reference evidence. Matches are one-to-one, and nothing is confirmed without a reviewer unless the tenant opts in. |
| Audit | `backend/app/services/audit.py` | Insert-only log of every AI step, human decision, ERP attempt and reconciliation decision. |

## Stack

- **Frontend:** Next.js (Vercel)
- **Backend:** FastAPI (Render)
- **Database:** Postgres (Neon / Supabase)
- **Storage:** Supabase Storage
- **Extraction:** Tesseract OCR + rule-based parsing (optional LLM path, flagged)

Entirely free-tier deployable — no paid infra required.

## Project structure

```
backend/
  app/
    routes/       # FastAPI route handlers (invoices, review, erp)
    services/     # extraction, matching, posting, audit logic
    connectors/   # ERP connector interface + mock ERP (swap point for SAP / NetSuite)
    models/       # SQLAlchemy models
  migrations/     # DB migrations
  scripts/        # seed data, dataset download helpers
frontend/
  app/            # Next.js app router pages
  components/     # shared UI components
docs/
  MVP_SPEC.md     # full MVP specification
```

## Status

Milestones 1 to 5 and the metrics dashboard are done, so the pipeline runs end to end from a receipt image to a paid, reconciled invoice. It is packaged for free hosting; see [`docs/DEPLOY.md`](docs/DEPLOY.md).

## Local setup

```bash
# 1. Start Postgres locally
docker compose up -d

# 2. Set up the Python backend
cd backend
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env

# 3. Create tables (re-run after pulling new milestones; it only adds missing tables)
python scripts/init_db.py

# 4. Seed demo tenant, vendors and POs
python scripts/seed.py

# 5. (Optional) download real sample invoice receipts for extraction testing
python scripts/download_sroie.py --n 25

# 6. Run the API
uvicorn app.main:app --reload
# -> http://localhost:8000/health

# 7. Run the review screen (second terminal)
cd ../frontend && npm install && npm run dev
# -> http://localhost:3000
```

Run the tests with `cd backend && python -m pytest -q`. To watch the ERP retry path in the demo, set the tenant's config to `{"erp": {"connector": "mock", "failure_rate": 0.5}}`.

To fill an empty database with a complete worked example, run `python scripts/init_db.py && python scripts/seed_demo.py` (instead of `seed.py`), then open http://localhost:3000/dashboard.

To demo reconciliation by hand, approve a few invoices (each one posts to the ERP and creates an expected payment), then build a statement and upload it at http://localhost:3000/reconcile:

```bash
cd backend && python scripts/make_bank_statement.py --out data/demo_statement.csv
```

## Roadmap and Status

The build is split into six milestones. Each one ends with something you can run and demo.

| #   | Milestone                                        | Status                              |
| --- | ------------------------------------------------ | ----------------------------------- |
| 1   | Repo, schema, seed data, real receipt dataset    | Done                                |
| 2   | Invoice ingestion and extraction with confidence | Done                                |
| 3   | PO matching, review queue, audit log             | Done                                |
| 4   | Mock ERP write-back and expected payments        | Done                                |
| 5   | Bank reconciliation                              | Done                                |
| 6   | Metrics dashboard and cloud deployment           | Dashboard done, ready to deploy     |

### Milestone 1: Foundation

**Objective:** a reproducible local environment with realistic data to build against.

- Multi-tenant Postgres schema: tenants, users, vendors, purchase orders, invoices, review decisions, expected payments, bank transactions, reconciliation matches, audit log.
- Seed script generating a demo tenant with vendors, POs and noisy synthetic bank transactions (fee deductions, date drift, truncated references).
- Downloader for the SROIE dataset (real scanned receipts with ground-truth company, date, address and total).
- FastAPI skeleton with a `/health` endpoint, Docker Compose for local Postgres.

**Done when:** `docker compose up`, `init_db.py` and `seed.py` produce a queryable database, and real receipts with ground truth are on disk.

### Milestone 2: Extraction with confidence

**Objective:** turn a receipt image into structured fields, and say how sure the system is and why.

- Tesseract OCR plus a rule-based parser for company, date and total. Every field returns a value, a confidence and a plain-English reason, for example `matched keyword line: 'Total Inclusive GST: 193.00'`.
- `POST /invoices/upload` stores the invoice with its confidence and flags.
- `scripts/eval_extraction.py` scores extraction against the real SROIE ground truth.

**Results on 100 held-out receipts** (receipts that were never inspected while building the extractor; code frozen at commit `fbd4bdd` before the run):

| Field   | Accuracy |
| ------- | -------- |
| Company | 59%      |
| Date    | 69%      |
| Total   | 47%      |
| Overall | 58.3%    |

On the 100 development receipts, total accuracy reached 63% after tuning. It fell to 47% on unseen receipts, so tuning on a small set overstated real accuracy by about 16 points. The held-out numbers are the ones to trust. An earlier version of the evaluation also counted a bare "SDN BHD" as a correct company match; that is fixed.

Every receipt with extraction confidence below 0.7 had at least one wrong field, both in earlier runs (21 of 21) and on the held-out set (26 of 26), so a low score is a reliable "look at this" signal. That is precision only. Many wrong totals still come out with high confidence, which is why Milestone 3 validates against a second source instead of trusting extraction confidence alone.

See [`docs/EVALUATION.md`](docs/EVALUATION.md) for the full method and results.

**Known ceiling:** a share of the misses are receipts where the OCR text itself is garbled. No parser fixes that, so the design routes uncertain items to a human instead of chasing more regex.

**Done when:** uploading a receipt returns fields with confidences and reasons, and the row is saved in Postgres.

### Milestone 3: Matching, routing and review

**Objective:** check extracted data against the system of record, and put a human in the loop for anything doubtful.

- **Matching service:** fuzzy vendor match (tolerates partial OCR names and legal suffixes), closest open PO by amount, configurable tolerance.
- **Anomaly flags with severity and a stated reason:** `no_vendor_match`, `weak_vendor_match`, `no_po_match`, `amount_mismatch`, `duplicate_invoice`, `possible_duplicate`, `low_extraction_confidence`, `missing_vendor`, `missing_total`, `missing_date`, `future_date`, `implausible_date`.
- **Routing:** an invoice is `fast_track` only when it has no flags and both extraction and PO-match confidence are high. Everything else gets full review. Nothing auto-approves unless the tenant explicitly opts in.
- **Review API:** a risk-sorted queue, invoice detail with its audit trail, and `approve`, `edit` or `reject` decisions.
- **Governance rules:** rejections need a reason, approving over a high-severity flag needs a written override reason, a decided invoice cannot be decided again, and an edit re-runs matching on the corrected values.
- **Audit log:** every AI step and human decision is recorded with actor, before state and after state, in the same transaction as the change it describes.
- **Test suite:** tests covering the matching rules, extraction regressions taken from real failures, end-to-end API flows, and the evaluation scoring.
- **Pipeline evaluation:** on 100 held-out receipts, 56 had a wrong vendor or total. Trusting extraction confidence alone would have let 18 of them skip review. The full system let 1 through, at the cost of about two extra human reviews for each additional error caught. About 88% of invoices still go to a human, so this is a safety result, not an automation-rate result.
- **Review screen (Next.js):** the receipt image next to the extracted fields, their reasons, the PO and the flags, with approve, correct and reject actions and the full history.

**Done when:** an uploaded invoice is matched and flagged, appears in the queue in risk order, can be approved, edited or rejected, and the full history is visible in its audit trail.

### Milestone 4: Mock ERP write-back

**Objective:** show the "write to a legacy system of record" step safely.

- **Connector interface** (`app/connectors/erp.py`): the pipeline only talks to an `ErpConnector` with one method, `post_invoice`. Errors say whether a retry can help (`ErpTransientError` for timeouts and 503s, `ErpRejectedError` for business rejections). A real SAP or NetSuite connector plugs in through `app/connectors/registry.py` without touching the pipeline.
- **Mock ERP** (`app/connectors/mock_erp.py`): keeps its own ledger table and commits through its own session, like an external system. It fails on purpose, either from a script (for tests and demos) or from per-tenant failure rates. It can simulate a 503, a business rejection, and the dangerous case: **a timeout after the document was already written**.
- **Posting service** (`app/services/posting.py`):
  - Every attempt for an invoice sends the same idempotency key, so a retry after a lost response gets the original document back instead of booking a second one.
  - Transient errors are retried with exponential backoff (`erp_max_attempts`, `erp_retry_backoff_seconds`). Business rejections are not retried.
  - Each attempt is audited and committed as it happens. No database transaction is held open during the ERP call.
  - On success the invoice becomes `posted`, and an **expected payment** (invoice date + `payment_terms_days`) is created for bank reconciliation.
- **Approval stays separate from posting:** an approval is committed before posting starts. If the ERP is down, the decision stands and the invoice moves to `post_failed`, where it shows in its own review tab with a **Retry posting** button.
- **API:** `POST /erp/invoices/{id}/post` (post or retry; re-posting a posted invoice is a no-op), `GET /erp/postings`, `GET /erp/expected-payments`, and `GET /erp/mock/documents` (the mock ledger, to show there are no duplicates).
- **Tests:** retry after a 503, a timeout after write producing exactly one ledger document, an outage followed by a manual retry, a rejection that is not retried, idempotent re-posting, and only approved invoices being postable (69 tests in total).

**Done when:** approving an invoice produces a `posted` invoice and an expected-payment record, and re-posting the same invoice does not create a second one. ✅

### Milestone 5: Bank reconciliation

**Objective:** match what the bank actually paid against what the books expected.

- **Statement parser** (`app/services/bank_csv.py`): handles what real exports look like:
  - preamble lines before the header, and comma, semicolon or tab delimiters
  - a signed Amount column or separate Withdrawals/Deposits columns
  - amounts written as `RM 1,234.50`, `(12.00)` or `12.00 DR`, and several date formats
  - opening and closing balance rows

  Column names are auto-detected, or set per tenant (`bank_csv` in the tenant config), so a new customer's bank is a config change, not a code change. Unreadable rows are reported by row number instead of failing the upload.
- **Re-uploads are safe:** an overlapping or repeated statement never duplicates lines. Each identical line is imported only as many times as it appears beyond what is already stored, so two real same-day payments of the same amount still both count.
- **Matcher** (`app/services/reconciliation.py`): pure functions that score each bank outflow against each expected payment:
  - **amount:** a fee added or deducted is tolerated, up to the larger of an absolute amount and a percentage
  - **date:** the payment must fall within a window of the due date
  - **reference:** the ERP document number or PO number (even truncated), or else the start of the vendor's name

  Every suggestion has a confidence and a reason, such as *"amount 38.40 is 0.50 less than expected 38.90 (within the 2.00 fee tolerance); paid 4 days after the expected date; bank text contains 'GERBANGALAFRES'…"*. Matches are one-to-one, so an invoice paid twice leaves the second payment unmatched. Near-ties are marked ambiguous.
- **Review:** confirm, reject (with a reason; a rejected pairing is never suggested again), or match manually (with a reason) for what the matcher missed. Confirming updates the bank line, the expected payment (`matched`) and the invoice (`paid`) together, with a before/after audit entry on the invoice. Auto-confirm is off unless the tenant sets `recon_auto_confirm_min_confidence`.
- **What still needs a person:** unexplained money out (duplicate payments, missing invoices, fees), and posted invoices still unpaid, marked overdue once past the date window.
- **Screen:** `/reconcile` in the frontend, with statement upload, a summary, suggestions showing their evidence, unmatched lines with manual matching, and outstanding payments. Paid invoices get their own tab in invoice review.
- **Demo data:** `scripts/make_bank_statement.py` builds a deliberately messy statement from the tenant's real expected payments. It includes fees, date drift, truncated names, missing references, one invoice paid twice, unpaid invoices and unrelated lines. `seed.py` no longer seeds bank lines.
- **Tests:** parser formats, matcher rules and the API flow .

**Done when:** uploading a synthetic statement produces suggested matches with reasons, and confirming one marks the expected payment as matched. ✅

### Milestone 6: Metrics and deployment

**Objective:** a public demo that reports measurable outcomes.

- **Metrics** (`app/services/metrics.py`, `GET /metrics`): computed from the rows and audit entries the pipeline already writes, so the dashboard cannot drift from the record. It covers the fast-track rate, human override rate, average and median upload-to-posted time, ERP retries, duplicates prevented, and the bank match rate.
- **A deliberately cautious savings estimate:** it uses the ends of the published ranges that flatter the system least ($10 manual, $3 automated), and counts only invoices that were fast-tracked, posted, and approved without changes. Anything a person fully reviewed counts as no saving. Time saved is not estimated, because there is no measured baseline for it.
- **Dashboard** (`/dashboard`): headline figures, how far invoices got, why they were flagged, and the details behind each rate. Receipts can now be uploaded from the review screen too.
- **Demo data** (`scripts/seed_demo.py`): pushes synthetic receipts through the real OCR, matching, review, ERP and reconciliation code, and leaves some work unfinished for visitors. The dashboard states that the activity is simulated.
- **Deployment:** a Docker image with Tesseract, a Render blueprint, images stored in Postgres (free servers lose their disk on restart), restricted CORS, and upload limits for the public demo.
- **CI:** GitHub Actions runs the tests, the whole flow on Postgres with real OCR, the frontend build and the image build.

**Done when:** the full flow runs on a public URL and the dashboard shows real numbers from a seeded run. The code is ready; the public URL needs the steps in [`docs/DEPLOY.md`](docs/DEPLOY.md).

### Known limitations

- Invoice data is real (SROIE receipts). Purchase orders and bank data are synthetic, generated for the demo, because no public dataset of real ones exists.
- Extraction accuracy is bounded by OCR quality on poor scans.
- The cost saving is an estimate against published industry benchmarks, not measured at a real customer.
- The hosted demo uses synthetic receipts, which are much cleaner than real scans. Its accuracy says nothing about real accuracy; [`docs/EVALUATION.md`](docs/EVALUATION.md) does.
- Authentication is simplified for the MVP. Every query is already scoped by tenant, so adding real auth changes one function.
- A Postgres status column stands in for a message queue. A production deployment would use SQS or Redis workers.
