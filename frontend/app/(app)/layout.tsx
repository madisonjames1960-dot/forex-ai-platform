import { Suspense } from "react";
import AppShell from "@/components/AppShell";

function Loading() {
  return (
    <div className="grid min-h-screen place-items-center">
      <div className="h-8 w-8 animate-spin rounded-full border-2 border-accent border-t-transparent" />
    </div>
  );
}

export default function AppLayout({ children }: { children: React.ReactNode }) {
  // AppShell reads the URL (usePathname), which is only known at runtime.
  return (
    <Suspense fallback={<Loading />}>
      <AppShell>{children}</AppShell>
    </Suspense>
  );
}
