"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import AuthForm from "@/components/AuthForm";
import { api, token } from "@/lib/api";

export default function SetupPage() {
  const router = useRouter();
  return (
    <AuthForm
      title="Create owner account"
      subtitle="This works only once. You need the setup key you put on the server (OWNER_SETUP_KEY)."
      submitLabel="Create account"
      fields={[
        { name: "setup_key", label: "Setup key", type: "password", autoComplete: "off" },
        { name: "name", label: "Your name", autoComplete: "name" },
        { name: "email", label: "Email", type: "email", autoComplete: "email" },
        { name: "password", label: "Password", type: "password", autoComplete: "new-password", minLength: 10, hint: "At least 10 characters." },
      ]}
      onSubmit={async (v) => {
        const r = await api<{ access_token: string }>("/api/auth/setup", { method: "POST", body: JSON.stringify(v) });
        token.set(r.access_token);
        router.replace("/settings");
      }}
      footer={<>Already set up? <Link className="text-accent-2 underline" href="/login">Sign in</Link></>}
    />
  );
}
