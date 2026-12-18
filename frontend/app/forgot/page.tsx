"use client";
import Link from "next/link";
import { useState } from "react";
import AuthForm from "@/components/AuthForm";
import { api } from "@/lib/api";

export default function ForgotPage() {
  const [done, setDone] = useState<string | null>(null);
  return (
    <AuthForm
      title="Forgot your password?"
      subtitle="Enter your email and we'll send you a link to set a new one."
      submitLabel="Send reset link"
      done={done}
      fields={[{ name: "email", label: "Email", type: "email", autoComplete: "email" }]}
      onSubmit={async (v) => {
        const r = await api<{ message: string }>("/api/auth/forgot", { method: "POST", body: JSON.stringify(v) });
        setDone(r.message);
      }}
      footer={<Link className="text-accent-2 underline" href="/login">Back to sign in</Link>}
    />
  );
}
