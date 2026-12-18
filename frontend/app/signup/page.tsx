"use client";
import Link from "next/link";
import { useState } from "react";
import AuthForm from "@/components/AuthForm";
import { api } from "@/lib/api";

export default function SignupPage() {
  const [done, setDone] = useState<string | null>(null);
  return (
    <AuthForm
      title="Create your account"
      subtitle="Practice with paper money first. Trading is risky: only use money you can afford to lose."
      submitLabel="Create account"
      done={done}
      fields={[
        { name: "name", label: "Your name", autoComplete: "name" },
        { name: "email", label: "Email", type: "email", autoComplete: "email" },
        { name: "password", label: "Password", type: "password", autoComplete: "new-password", minLength: 10, hint: "At least 10 characters." },
      ]}
      onSubmit={async (v) => {
        const r = await api<{ message: string }>("/api/auth/register", { method: "POST", body: JSON.stringify(v) });
        setDone(r.message);
      }}
      footer={<>Have an account? <Link className="text-accent-2 underline" href="/login">Sign in</Link></>}
    />
  );
}
