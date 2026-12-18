"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import AuthForm from "@/components/AuthForm";
import ServerStatus from "@/components/ServerStatus";
import { api, token } from "@/lib/api";
import { useServerWake } from "@/lib/useServerWake";

export default function LoginPage() {
  const router = useRouter();
  const [status, setStatus] = useState({ needs_setup: false, signups_open: false, email_ready: false });
  const wake = useServerWake();

  useEffect(() => {
    api<typeof status>("/api/auth/setup-status").then(setStatus).catch(() => {});
  }, []);

  return (
    <AuthForm
      title="Sign in"
      subtitle="Welcome back to your trading intelligence platform."
      notice={wake.ready ? null : <ServerStatus wake={wake} />}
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
      footer={<>
        {status.needs_setup && <p className="mb-2">First time here? <Link className="text-accent-2 underline" href="/setup">Create the owner account</Link></p>}
        {status.signups_open && <p className="mb-2">New here? <Link className="text-accent-2 underline" href="/signup">Create an account</Link></p>}
        {status.email_ready && <p className="mb-2"><Link className="underline hover:text-ink" href="/forgot">Forgot password?</Link>
          {" · "}<Link className="underline hover:text-ink" href="/verify">Didn&apos;t get the email?</Link></p>}
        <Link className="underline hover:text-ink" href="/">What is Forex AI?</Link>
      </>}
    />
  );
}
