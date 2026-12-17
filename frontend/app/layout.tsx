import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Forex AI Platform",
  description: "AI-assisted Forex market intelligence with independent risk controls",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = { themeColor: "#0a0a12", width: "device-width", initialScale: 1 };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="min-h-full font-sans">{children}</body>
    </html>
  );
}
