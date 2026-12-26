import type { Metadata, Viewport } from "next";
import PwaRegister from "@/components/PwaRegister";
import "./globals.css";

export const metadata: Metadata = {
  title: "Forex AI Platform",
  applicationName: "Forex AI",
  description: "AI-assisted Forex market intelligence with independent risk controls",
  robots: { index: false, follow: false },
  appleWebApp: { capable: true, title: "Forex AI", statusBarStyle: "black-translucent" },
  icons: {
    icon: [{ url: "/favicon.ico" }, { url: "/icons/icon-192.png", type: "image/png", sizes: "192x192" }],
    apple: [{ url: "/icons/apple-touch-icon.png", sizes: "180x180" }],
  },
  formatDetection: { telephone: false },
};

export const viewport: Viewport = {
  themeColor: "#0a0a12",
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  colorScheme: "dark",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="h-full antialiased">
      <head>
        {/* Start waking the back end the moment any page opens, before the app's code has loaded. */}
        <script dangerouslySetInnerHTML={{ __html: "try{fetch('/api/health',{cache:'no-store'}).catch(function(){})}catch(e){}" }} />
      </head>
      <body className="min-h-full font-sans">
        <PwaRegister />
        {children}
      </body>
    </html>
  );
}
