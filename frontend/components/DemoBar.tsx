"use client";
import { useEffect, useState } from "react";
import { API, getDemoStatus } from "../lib/api";

const REPO = "https://github.com/iammoizzah/ap-lastmile-pipeline";

/** Tells first-time visitors what they are looking at, and why the first load can be slow. */
export default function DemoBar() {
  const [state, setState] = useState<"quiet" | "waking" | "demo">("quiet");
  useEffect(() => {
    // The free API server sleeps when idle. Say so instead of leaving "Loading…" up for a minute.
    const timer = setTimeout(() => { if (!API.includes("localhost")) setState("waking"); }, 2500);
    getDemoStatus().then((d) => setState(d.demo ? "demo" : "quiet")).catch(() => setState("quiet"))
      .finally(() => clearTimeout(timer));
    return () => clearTimeout(timer);
  }, []);

  if (state === "quiet") return null;
  if (state === "waking") {
    return <div className="banner info" role="status">Waking the free demo server. The first visit can take about a minute; this page will load by itself.</div>;
  }
  return (
    <div className="banner info">
      <strong>Live demo, made-up data.</strong> The system reads each receipt, checks it against purchase orders, and asks a person
      before anything reaches the accounting system. <a href={REPO}>How it works</a>
    </div>
  );
}
