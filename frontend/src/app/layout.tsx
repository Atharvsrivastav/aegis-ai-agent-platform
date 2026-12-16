import type { Metadata } from "next";
import "./globals.css";
import { ToastProvider } from "@/components/feedback/toast-provider";

export const metadata: Metadata = {
  title: {
    default: "AEGIS Console",
    template: "%s | AEGIS Console",
  },
  description: "AEGIS — AI Agent Reliability, Security & Observability Platform",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#09090b] text-zinc-100 antialiased">
        <ToastProvider>{children}</ToastProvider>
      </body>
    </html>
  );
}
