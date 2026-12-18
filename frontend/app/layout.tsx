import "./globals.css";
import type { ReactNode } from "react";

export const metadata = { title: "AP last-mile pipeline", description: "Invoice review and bank reconciliation for AI-extracted invoices" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
