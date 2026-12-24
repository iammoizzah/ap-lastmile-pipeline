"use client";
import { useCallback, useEffect, useState } from "react";
import {
  BankLine, MatchSuggestion, OutstandingPayment, Reconciliation, StatementResult,
  decideMatch, getReconciliation, matchManually, money, uploadStatement,
  API, getDemoStatus,
} from "../../lib/api";
import DemoBar from "../../components/DemoBar";
import Nav from "../../components/Nav";

const pct = (n: number | null) => (n === null ? "manual" : `${Math.round(n * 100)}%`);
const signed = (n: number) => <span className={n < 0 ? "amount neg" : "amount"}>{n < 0 ? "−" : "+"}{money(Math.abs(n))}</span>;

export default function ReconcilePage() {
  const [data, setData] = useState<Reconciliation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await getReconciliation());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  async function act(fn: () => Promise<unknown>, message: string) {
    setError(null);
    try {
      await fn();
      setNotice(message);
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const s = data?.summary;
  return (
    <div className="shell" style={{ height: "auto", minHeight: "100vh" }}>
      <header className="top">
        <h1>Bank reconciliation</h1>
        {data && <span className="muted">as of {data.as_of}</span>}
        <Nav />
      </header>
      <DemoBar />
      {error && <div className="banner bad" role="alert">{error}</div>}
      {notice && <div className="banner good" role="status" onClick={() => setNotice(null)}>{notice}</div>}

      <main className="recon">
        <Upload onDone={(r) => { setNotice(summarise(r)); load(); }} onError={setError} />

        {s && (
          <div className="stats">
            <Stat n={s.suggested} label="suggested matches to review" />
            <Stat n={s.confirmed} label="payments reconciled" />
            <Stat n={s.unmatched_outflows} label="unexplained payments out" warn={s.unmatched_outflows > 0} />
            <Stat n={s.outstanding_payments} label="invoices not yet paid" />
            <Stat n={s.overdue_payments} label="overdue" warn={s.overdue_payments > 0} />
          </div>
        )}

        {!data ? <p className="muted">Loading…</p> : (
          <>
            <h2>Suggested matches ({data.suggestions.length})</h2>
            {data.suggestions.length === 0 && <p className="muted">Nothing waiting. Upload a statement to get suggestions.</p>}
            {data.suggestions.map((m) => (
              <Suggestion key={m.id} m={m}
                onConfirm={(reason) => act(() => decideMatch(m.id, "confirm", reason), `Reconciled ${m.payment.vendor ?? "payment"} ${money(m.payment.amount)}.`)}
                onReject={(reason) => act(() => decideMatch(m.id, "reject", reason), "Suggestion rejected. The bank line is back in the unmatched list.")} />
            ))}

            <h2>Bank lines with no match ({data.unmatched_transactions.length})</h2>
            <p className="muted">Money out that matches no invoice needs a person: a duplicate payment, a missing invoice, or a fee.</p>
            <Unmatched lines={data.unmatched_transactions} payments={data.outstanding_payments}
              onMatch={(t, p, reason) => act(() => matchManually(t, p, reason), "Matched manually.")} />

            <h2>Invoices posted but not yet paid ({data.outstanding_payments.length})</h2>
            <Outstanding payments={data.outstanding_payments} />

            <details className="history">
              <summary>Reconciled ({data.confirmed.length})</summary>
              <table className="lines" style={{ marginTop: 8 }}>
                <thead><tr><th>Bank date</th><th>Bank text</th><th>Vendor</th><th>How</th><th className="num">Paid</th><th className="num">Diff</th></tr></thead>
                <tbody>
                  {data.confirmed.map((c) => (
                    <tr key={c.id}>
                      <td>{c.transaction.date}</td>
                      <td>{c.transaction.description} {c.transaction.reference}</td>
                      <td>{c.payment.vendor} <small className="muted">{c.payment.erp_document_id}</small></td>
                      <td>{c.match_type === "manual" ? `manual: ${c.decision_reason ?? ""}` : `suggested, ${pct(c.confidence)}`}</td>
                      <td className="num">{money(-c.transaction.amount)}</td>
                      <td className="num">{c.amount_difference ? money(c.amount_difference) : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          </>
        )}
      </main>
    </div>
  );
}

function summarise(r: StatementResult) {
  const parts = [`Imported ${r.inserted} bank lines`];
  if (r.duplicates_skipped) parts.push(`skipped ${r.duplicates_skipped} already imported`);
  if (r.errors.length) parts.push(`${r.errors.length} unreadable (row ${r.errors.map((e) => e.row).join(", ")})`);
  parts.push(`${r.suggestions_created} suggested match${r.suggestions_created === 1 ? "" : "es"}`);
  if (r.auto_confirmed) parts.push(`${r.auto_confirmed} auto-confirmed`);
  return parts.join(", ") + ".";
}

function Stat({ n, label, warn }: { n: number; label: string; warn?: boolean }) {
  return <div className={warn ? "stat warn" : "stat"}><b>{n}</b><span>{label}</span></div>;
}

function Upload({ onDone, onError }: { onDone: (r: StatementResult) => void; onError: (m: string) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [demo, setDemo] = useState(false);
  useEffect(() => { getDemoStatus().then((d) => setDemo(d.demo)).catch(() => undefined); }, []);
  return (
    <div className="upload">
      <strong>Bank statement</strong>
      <input type="file" accept=".csv,.txt" aria-label="Bank statement CSV" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      <div className="buttons">
        <button className="primary" disabled={!file || busy} onClick={async () => {
          setBusy(true);
          try { onDone(await uploadStatement(file!)); } catch (e) { onError((e as Error).message); }
          setBusy(false);
        }}>{busy ? "Uploading…" : "Upload and match"}</button>
      </div>
      <small>CSV from any bank. Re-uploading an overlapping statement never duplicates lines.
        {demo && <> Nothing to upload? <a href={`${API}/demo/statement`}>Download a sample statement</a>. Use made-up data only: this demo is public.</>}</small>
    </div>
  );
}

function Suggestion({ m, onConfirm, onReject }: { m: MatchSuggestion; onConfirm: (r?: string) => void; onReject: (r: string) => void }) {
  const [reason, setReason] = useState("");
  const t = m.transaction, p = m.payment;
  return (
    <div className="card">
      <div className="pair">
        <div>
          <h4>Bank line · {t.date}</h4>
          <p>{t.description} {t.reference && <span className="muted">· {t.reference}</span>}</p>
          <p>{signed(t.amount)}</p>
        </div>
        <div>
          <h4>Expected payment · due {p.expected_date ?? "—"}</h4>
          <p>{p.vendor ?? "Unknown vendor"} <span className="muted">· {p.erp_document_id}{p.po_number ? ` · ${p.po_number}` : ""}</span></p>
          <p><span className="amount">{money(p.amount)}</span>
            {m.amount_difference ? <span className="muted"> · difference {money(m.amount_difference)}</span> : null}</p>
        </div>
      </div>
      <ul className="why">{(m.reason ?? "").split("; ").map((r, i) => <li key={i}>{r}</li>)}</ul>
      <div className="card-foot">
        <input placeholder="Reason (required to reject)" value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Reason" />
        <div className="buttons">
          <button className="primary" onClick={() => onConfirm(reason.trim() || undefined)}>Confirm match</button>
          <button className="danger" disabled={!reason.trim()} onClick={() => onReject(reason.trim())}>Reject</button>
        </div>
        <span className={`pill conf ${m.ambiguous ? "warn" : (m.confidence ?? 0) >= 0.85 ? "good" : ""}`}>
          {m.ambiguous ? "ambiguous · " : ""}{pct(m.confidence)} sure
        </span>
      </div>
    </div>
  );
}

function Unmatched({ lines, payments, onMatch }: { lines: BankLine[]; payments: OutstandingPayment[]; onMatch: (t: string, p: string, r: string) => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const [pick, setPick] = useState("");
  const [reason, setReason] = useState("");
  if (lines.length === 0) return <p className="muted">Every bank line is explained.</p>;
  return (
    <table className="lines">
      <thead><tr><th>Date</th><th>Description</th><th>Reference</th><th className="num">Amount</th><th /></tr></thead>
      <tbody>
        {lines.map((t) => (
          <tr key={t.id}>
            <td>{t.date}</td><td>{t.description}</td><td>{t.reference}</td>
            <td className="num">{signed(t.amount)}</td>
            <td style={{ width: open === t.id ? "45%" : undefined }}>
              {t.amount < 0 && payments.length > 0 && (open === t.id ? (
                <div className="card-foot" style={{ marginTop: 0 }}>
                  <select value={pick} onChange={(e) => setPick(e.target.value)} aria-label="Expected payment">
                    <option value="">Choose the invoice it paid…</option>
                    {payments.map((p) => <option key={p.id} value={p.id}>{p.vendor} · {money(p.amount)} · due {p.expected_date}</option>)}
                  </select>
                  <input placeholder="Why (required)" value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Reason for manual match" />
                  <div className="buttons">
                    <button className="primary" disabled={!pick || !reason.trim()} onClick={() => { onMatch(t.id, pick, reason.trim()); setOpen(null); }}>Match</button>
                    <button onClick={() => setOpen(null)}>Cancel</button>
                  </div>
                </div>
              ) : (
                <div className="buttons"><button onClick={() => { setOpen(t.id); setPick(""); setReason(""); }}>Match manually</button></div>
              ))}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Outstanding({ payments }: { payments: OutstandingPayment[] }) {
  if (payments.length === 0) return <p className="muted">Nothing outstanding.</p>;
  return (
    <table className="lines">
      <thead><tr><th>Vendor</th><th>ERP document</th><th>PO</th><th>Due</th><th className="num">Amount</th><th /></tr></thead>
      <tbody>
        {payments.map((p) => (
          <tr key={p.id}>
            <td>{p.vendor}</td><td>{p.erp_document_id}</td><td>{p.po_number ?? "—"}</td><td>{p.expected_date}</td>
            <td className="num">{money(p.amount)}</td>
            <td>{p.overdue ? <span className="pill bad">overdue</span> : <span className="pill">not due yet</span>}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
