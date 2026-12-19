export const API = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/+$/, "");

export type Severity = "high" | "medium" | "low";
export interface Flag { code: string; reason: string; severity: Severity }
export interface QueueItem {
  id: string; status: string; vendor: string | null; date: string | null; total: number | null;
  extraction_confidence: number | null; match_confidence: number | null;
  route: "fast_track" | "review"; risk_score: number; flags: string[]; uploaded_at: string | null;
}
export interface AuditEntry {
  at: string | null; actor: string; action: string;
  before: Record<string, unknown> | null; after: Record<string, unknown> | null;
}
export interface ErpPosting {
  status: "pending" | "posted" | "failed"; connector: string; erp_document_id: string | null;
  attempts: number; last_error: string | null; idempotency_key: string; posted_at: string | null;
}
export interface ExpectedPayment { id: string; amount: number; status: string; expected_date: string | null }
export interface Detail extends Omit<QueueItem, "flags"> {
  flags: Flag[];
  matched_po: { id: string; po_number: string; expected_amount: number; status: string } | null;
  erp_posting: ErpPosting | null;
  expected_payment: ExpectedPayment | null;
  audit_trail: AuditEntry[];
}
export interface DecisionBody {
  action: "approve" | "edit" | "reject"; reason?: string; reviewer: string;
  edited_fields?: { vendor: string; date: string; total: string };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API}${path}`, { cache: "no-store", ...init });
  } catch {
    throw new Error(API.includes("localhost")
      ? `Can't reach the API at ${API}. Start it with: uvicorn app.main:app --reload`
      : "Can't reach the server. It sleeps when idle and takes about a minute to wake, so try again shortly.");
  }
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) detail = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch { /* keep the generic message */ }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const getQueue = (status: string) =>
  request<{ count: number; items: QueueItem[] }>(`/review/queue?status=${status}&limit=200`);
export const getDetail = (id: string) => request<Detail>(`/review/${id}`);
export const decide = (id: string, body: DecisionBody) =>
  request<{ invoice_id: string; status: string; action: string; remaining_flags: string[]; erp: ErpPosting | null }>(
    `/review/${id}/decision`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
export const postToErp = (id: string) =>
  request<{ invoice_id: string; status: string; already_posted: boolean; erp: ErpPosting }>(
    `/erp/invoices/${id}/post`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reviewer: "demo-reviewer" }) });
export interface BankLine {
  id: string; date: string; amount: number; description: string | null; reference: string | null;
  status: "unmatched" | "suggested" | "matched"; batch_id: string | null;
}
export interface OutstandingPayment {
  id: string; invoice_id: string; amount: number; expected_date: string | null; vendor: string | null;
  po_number: string | null; erp_document_id: string | null; status: string; overdue: boolean;
}
export interface MatchSuggestion {
  id: string; confidence: number | null; reason: string | null; amount_difference: number | null;
  ambiguous: boolean; transaction: BankLine; payment: OutstandingPayment;
}
export interface ConfirmedMatch {
  id: string; match_type: "suggested" | "manual"; confidence: number | null; amount_difference: number | null;
  decision_reason: string | null; transaction: BankLine; payment: OutstandingPayment;
}
export interface Reconciliation {
  as_of: string;
  summary: { suggested: number; confirmed: number; unmatched_transactions: number; unmatched_outflows: number;
             outstanding_payments: number; overdue_payments: number };
  suggestions: MatchSuggestion[]; confirmed: ConfirmedMatch[];
  unmatched_transactions: BankLine[]; outstanding_payments: OutstandingPayment[];
}
export interface StatementResult {
  batch_id: string; rows_read: number; inserted: number; duplicates_skipped: number;
  errors: { row: number; error: string }[]; suggestions_created: number; auto_confirmed: number;
}
const json = (body: unknown): RequestInit =>
  ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
export const getReconciliation = () => request<Reconciliation>("/reconcile");
export const uploadStatement = (file: File) => {
  const form = new FormData();
  form.append("file", file);
  return request<StatementResult>("/reconcile/statements", { method: "POST", body: form });
};
export const decideMatch = (id: string, action: "confirm" | "reject", reason?: string) =>
  request<{ match_id: string; status: string }>(`/reconcile/matches/${id}/decision`,
    json({ action, reason, reviewer: "demo-reviewer" }));
export const matchManually = (txnId: string, paymentId: string, reason: string) =>
  request<{ match_id: string; status: string }>(`/reconcile/transactions/${txnId}/match`,
    json({ expected_payment_id: paymentId, reason, reviewer: "demo-reviewer" }));
export interface Metrics {
  simulated_activity: boolean;
  invoices: { total: number; by_status: Record<string, number>; average_extraction_confidence: number | null;
              stages: { stage: string; count: number }[] };
  routing: { fast_track: number; review: number; fast_track_rate: number | null;
             fast_track_decided: number; fast_track_changed: number };
  review: { decided: number; approved_unchanged: number; corrected: number; rejected: number;
            human_override_rate: number | null; flag_overrides: number; flag_override_rate: number | null };
  flags: { code: string; count: number }[];
  erp: { posted: number; failed: number; attempts: number; posted_first_try: number; duplicates_prevented: number };
  cycle_time: { invoices: number; average_seconds: number | null; median_seconds: number | null };
  reconciliation: { expected_payments: number; matched: number; match_rate: number | null; suggestions_decided: number;
                    suggestions_accepted: number; suggestion_acceptance_rate: number | null; manual_matches: number };
  savings: { qualifying_invoices: number; manual_cost: number; automated_cost: number; currency: string; estimated_saving: number };
}
export const getMetrics = () => request<Metrics>("/metrics");
export const getDemoStatus = () => request<{ demo: boolean }>("/demo/status");
export const uploadReceipt = (file: File) => {
  const form = new FormData();
  form.append("file", file);
  return request<{ invoice_id: string; status: string; route: string }>("/invoices/upload", { method: "POST", body: form });
};
export const fileUrl = (id: string) => `${API}/invoices/${id}/file`;
export const money = (n: number | null) =>
  n === null ? "—" : n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
