"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";

const PAGES = [
  { href: "/", label: "Invoice review" },
  { href: "/reconcile", label: "Reconciliation" },
  { href: "/dashboard", label: "Metrics" },
];

export default function Nav() {
  const path = usePathname();
  return (
    <nav className="nav" aria-label="Pages">
      {PAGES.map((p) => (
        <Link key={p.href} className="navlink" href={p.href} aria-current={path === p.href ? "page" : undefined}>{p.label}</Link>
      ))}
    </nav>
  );
}
