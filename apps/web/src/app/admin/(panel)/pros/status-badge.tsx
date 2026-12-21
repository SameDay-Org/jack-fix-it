import type { ReactNode } from "react";

import { Badge, type BadgeTone } from "@/components/panel/badge";

import type { ProDocument, ProStatus } from "./pros";

// Pending asks for a decision (amber, ink on it); approved is settled; rejected and superseded
// are quiet. A word always goes with the color.
const TONE: Record<ProStatus | ProDocument["status"], BadgeTone> = {
  pending: "warning",
  approved: "success",
  rejected: "neutral",
  superseded: "neutral",
};

/** The status of a pro's verification or of one of their documents. */
export function StatusBadge({
  status,
  className,
  children,
}: {
  status: ProStatus | ProDocument["status"];
  className?: string;
  children: ReactNode;
}) {
  return (
    <Badge tone={TONE[status]} className={className}>
      {children}
    </Badge>
  );
}
