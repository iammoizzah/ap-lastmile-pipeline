"use client";
import { useEffect, useState } from "react";
import { API, getDemoStatus, uploadReceipt } from "../lib/api";

export default function ReceiptUpload({ onUploaded, onError }: { onUploaded: (id: string, message: string) => void; onError: (m: string) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [demo, setDemo] = useState(false);
  useEffect(() => { getDemoStatus().then((d) => setDemo(d.demo)).catch(() => undefined); }, []);

  async function send() {
    if (!file) return;
    setBusy(true);
    try {
      const r = await uploadReceipt(file);
      onUploaded(r.invoice_id, r.status !== "pending_review" ? `Receipt read. Status: ${r.status.replace(/_/g, " ")}.`
        : r.route === "fast_track" ? "Receipt read with no problems found. It still needs your approval."
        : "Receipt read and sent to full review.");
    } catch (e) {
      onError((e as Error).message);
    }
    setBusy(false);
  }

  return (
    <div className="upload slim">
      <strong>New receipt</strong>
      <input type="file" accept="image/*" aria-label="Receipt image" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      <div className="buttons"><button className="primary" disabled={!file || busy} onClick={send}>{busy ? "Reading…" : "Upload and read"}</button></div>
      {demo && <small>No receipt? <a href={`${API}/demo/receipt`}>Download a sample</a>. Don&apos;t upload real ones: this demo is public.</small>}
    </div>
  );
}
