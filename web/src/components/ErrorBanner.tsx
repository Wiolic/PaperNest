import type { ReactNode } from "react";

export function ErrorBanner({
  children,
  tone = "danger",
}: {
  children: ReactNode;
  tone?: "danger" | "warn" | "info";
}) {
  return (
    <div className={`banner ${tone === "danger" ? "" : tone}`} role="alert">
      {children}
    </div>
  );
}
