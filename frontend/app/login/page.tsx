"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import AuthForm from "@/components/AuthForm";
import { api, token } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const [needsSetup, setNeedsSetup] = useState(false);

  useEffect(() => {
    api<{ needs_setup: boolean }>("/api/auth/setup-status").then((r) => setNeedsSetup(r.needs_setup)).catch(() => {});
  }, []);

  return (
    <AuthForm
      title="Sign in"
      subtitle="Owner access to your trading intelligence platform."
      submitLabel="Sign in"
      fields={[
        { name: "email", label: "Email", type: "email", autoComplete: "email" },
        { name: "password", label: "Password", type: "password", autoComplete: "current-password" },
      ]}
      onSubmit={async (v) => {
        const r = await api<{ access_token: string }>("/api/auth/login", {
          method: "POST", body: JSON.stringify({ email: v.email, password: v.password }),
        });
        token.set(r.access_token);
        router.replace("/overview");
      }}
      footer={needsSetup ? <>First time here? <Link className="text-accent-2 underline" href="/setup">Create the owner account</Link></> : null}
    />
  );
}
