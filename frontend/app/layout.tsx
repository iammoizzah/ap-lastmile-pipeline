import "./globals.css";
import type { ReactNode } from "react";

const title = "AP Last-Mile Pipeline";
const description = "Reads invoices, checks them against purchase orders, asks a person before posting, never books one twice, and reconciles them with the bank.";

export const metadata = {
  metadataBase: new URL("https://ap-lastmile-pipeline.vercel.app"),
  title,
  description,
  openGraph: { title, description, url: "/", type: "website", images: [{ url: "/og.png", width: 1200, height: 630, alt: "The invoice review screen" }] },
  twitter: { card: "summary_large_image", title, description, images: ["/og.png"] },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
