"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import AuthForm from "@/components/AuthForm";
import { api, token } from "@/lib/api";

// Opened from the reset email (?token=...).
export default function ResetPage() {
  const router = useRouter();
  return (
    <AuthForm
      title="Set a new password"
      subtitle="This signs you out on every other device."
      submitLabel="Save new password"
      fields={[
        { name: "password", label: "New password", type: "password", autoComplete: "new-password", minLength: 10, hint: "At least 10 characters." },
      ]}
      onSubmit={async (v) => {
        const t = new URLSearchParams(window.location.search).get("token") || "";
        const r = await api<{ access_token: string }>("/api/auth/reset", { method: "POST", body: JSON.stringify({ token: t, password: v.password }) });
        token.set(r.access_token);
        router.replace("/overview");
      }}
      footer={<Link className="text-accent-2 underline" href="/forgot">Ask for a new link</Link>}
    />
  );
}
