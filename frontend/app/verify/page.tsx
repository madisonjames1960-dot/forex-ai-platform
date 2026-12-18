"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import AuthForm from "@/components/AuthForm";
import { api, token } from "@/lib/api";

// Opened from the sign-up email (?token=...). Without a token it offers to send the link again.
export default function VerifyPage() {
  const router = useRouter();
  const [link, setLink] = useState<string | null>(null);
  const [state, setState] = useState<"none" | "checking" | "failed">("none");
  const [error, setError] = useState("");
  const [done, setDone] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    const t = new URLSearchParams(window.location.search).get("token");
    if (!t || started.current) return;
    started.current = true;
    queueMicrotask(() => { setLink(t); setState("checking"); });
    api<{ access_token: string }>("/api/auth/verify", { method: "POST", body: JSON.stringify({ token: t }) })
      .then((r) => { token.set(r.access_token); router.replace("/settings"); })
      .catch((e) => { setState("failed"); setError(e instanceof Error ? e.message : "This link didn't work."); });
  }, [router]);

  if (link && state === "checking") {
    return <div className="grid min-h-screen place-items-center text-sm text-muted">Confirming your email...</div>;
  }
  return (
    <AuthForm
      title="Confirm your email"
      subtitle={state === "failed" ? error : "Enter your email and we'll send the confirmation link again."}
      submitLabel="Send the link again"
      done={done}
      fields={[{ name: "email", label: "Email", type: "email", autoComplete: "email" }]}
      onSubmit={async (v) => {
        const r = await api<{ message: string }>("/api/auth/resend-verification", { method: "POST", body: JSON.stringify(v) });
        setDone(r.message);
      }}
      footer={<Link className="text-accent-2 underline" href="/login">Back to sign in</Link>}
    />
  );
}
