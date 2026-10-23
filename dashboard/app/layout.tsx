import type { Metadata } from "next";
import { Suspense } from "react";
import { Header } from "@/components/Header";
import "./globals.css";

export const metadata: Metadata = {
  title: "Paper Trading Dashboard",
  description: "Paper executions, positions, risk and results for the NSE intraday bot",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <div className="shell">
          <Suspense>
            <Header />
          </Suspense>
          <Suspense>{children}</Suspense>
        </div>
      </body>
    </html>
  );
}
