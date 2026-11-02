import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Review log",
  description: "A recorded trace of what the agent reviewed, across projects, over time.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
