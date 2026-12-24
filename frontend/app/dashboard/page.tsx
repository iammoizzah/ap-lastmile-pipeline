"use client";
import { useEffect, useState } from "react";
import DemoBar from "../../components/DemoBar";
import Nav from "../../components/Nav";
import { Metrics, getMetrics } from "../../lib/api";

const pct = (n: number | null) => (n === null ? "—" : `${Math.round(n * 100)}%`);
function duration(s: number | null) {
  if (s === null) return "—";
  if (s < 1) return "under 1 s";
  if (s < 90) return `${s < 10 ? s.toFixed(1) : Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return s < 172800 ? `${(s / 3600).toFixed(1)} h` : `${(s / 86400).toFixed(1)} days`;
}

export default function Dashboard() {
  const [m, setM] = useState<Metrics | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { getMetrics().then(setM).catch((e: Error) => setError(e.message)); }, []);

  return (
    <div className="shell" style={{ height: "auto", minHeight: "100vh" }}>
      <header className="top"><h1>Metrics</h1><Nav /></header>
      <DemoBar />
      {error && <div className="banner bad" role="alert">{error}</div>}
      <main className="recon">
        {!m ? !error && <p className="muted">Loading…</p> : <Body m={m} />}
      </main>
    </div>
  );
}

function Body({ m }: { m: Metrics }) {
  const r = m.review, rec = m.reconciliation, s = m.savings;
  return (
    <>
      {m.simulated_activity && (
        <p className="card"><strong>Simulated activity.</strong> The receipts are synthetic and a script played the reviewer, so
          these numbers show what the system measures, not how it would perform for a real customer. Accuracy on real
          scanned receipts is reported in the project&apos;s evaluation document.</p>
      )}
      <div className="stats">
        <Tile label="Invoices received" value={String(m.invoices.total)} note={`${m.invoices.by_status.pending_review ?? 0} waiting for review`} />
        <Tile label="Fast-tracked" value={pct(m.routing.fast_track_rate)} note={`${m.routing.review} sent to full review`} />
        <Tile label="Human override rate" value={pct(r.human_override_rate)} note={`${r.corrected} corrected, ${r.rejected} rejected of ${r.decided} decided`} />
        <Tile label="Average upload to posted" value={duration(m.cycle_time.average_seconds)} note={m.simulated_activity ? "mostly a script deciding instantly, so not a real-world time" : `median ${duration(m.cycle_time.median_seconds)}, ${m.cycle_time.invoices} invoices`} />
        <Tile label="Payments reconciled" value={pct(rec.match_rate)} note={`${rec.matched} of ${rec.expected_payments} expected`} />
        <Tile label="Estimated saving" value={`$${s.estimated_saving.toLocaleString("en-US")}`} note={`${s.qualifying_invoices} untouched fast-track invoices`} />
      </div>

      <div className="charts">
        <section className="card">
          <h2>How far invoices got</h2>
          <Bars rows={m.invoices.stages.map((x) => ({ label: x.stage, n: x.count }))} of={m.invoices.total} />
        </section>
        <section className="card">
          <h2>Why invoices were flagged</h2>
          {m.flags.length === 0 ? <p className="muted">No flags raised.</p>
            : <Bars rows={m.flags.map((f) => ({ label: f.code.replace(/_/g, " "), n: f.count }))} of={m.invoices.total} />}
        </section>
      </div>

      <h2>Details</h2>
      <table className="lines">
        <tbody>
          <Row k="Average extraction confidence" v={pct(m.invoices.average_extraction_confidence)} />
          <Row k="Fast-tracked invoices the reviewer still changed or rejected" v={`${m.routing.fast_track_changed} of ${m.routing.fast_track_decided}`} />
          <Row k="Approved over a high-severity flag, with a written reason" v={`${r.flag_overrides} (${pct(r.flag_override_rate)} of approvals)`} />
          <Row k="Posted to the ERP on the first try" v={`${m.erp.posted_first_try} of ${m.erp.posted}`} />
          <Row k="Duplicate ERP documents prevented after a lost response" v={String(m.erp.duplicates_prevented)} />
          <Row k="Invoices the ERP has not accepted" v={String(m.erp.failed)} />
          <Row k="Suggested bank matches the reviewer accepted" v={`${rec.suggestions_accepted} of ${rec.suggestions_decided}`} />
          <Row k="Bank matches made by hand" v={String(rec.manual_matches)} />
        </tbody>
      </table>
      <p className="muted">
        The saving is an estimate, not a measurement: ${s.manual_cost} to process an invoice by hand minus ${s.automated_cost} automated,
        the cautious ends of published ranges ($10–15 and $2–3). It counts only invoices that were fast-tracked, posted, and
        approved without changes. Anything a person fully reviewed is counted as no saving.
      </p>
    </>
  );
}

function Tile({ label, value, note }: { label: string; value: string; note: string }) {
  return <div className="stat"><span>{label}</span><b>{value}</b><small>{note}</small></div>;
}
function Row({ k, v }: { k: string; v: string }) {
  return <tr><td>{k}</td><td className="num">{v}</td></tr>;
}
function Bars({ rows, of }: { rows: { label: string; n: number }[]; of: number }) {
  const max = Math.max(1, ...rows.map((r) => r.n));
  return (
    <dl className="bars">
      {rows.map((r) => [
        <dt key={`${r.label}-t`}>{r.label}</dt>,
        <dd key={`${r.label}-d`} title={`${r.label}: ${r.n} of ${of} invoices (${pct(of ? r.n / of : null)})`}>
          {r.n > 0 && <span className="bar" style={{ width: `${(r.n / max) * 85}%` }} />}<b>{r.n}</b>
        </dd>,
      ])}
    </dl>
  );
}
