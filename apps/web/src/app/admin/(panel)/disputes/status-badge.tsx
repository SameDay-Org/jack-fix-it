import type { ReactNode } from "react";

import { Badge, type BadgeTone } from "@/components/panel/badge";

import type { DisputeStatus } from "./disputes";

// Open waits on the team (amber, ink on it); resolved is a settled fact.
const TONE: Record<DisputeStatus, BadgeTone> = {
  open: "warning",
  resolved: "neutral",
};

export function StatusBadge({ status, children }: { status: DisputeStatus; children: ReactNode }) {
  return <Badge tone={TONE[status]}>{children}</Badge>;
}

/**
 * The chip of a dispute whose refund Stripe failed or canceled: the money did not go back, and
 * staff repair it. The panel's red, with its words.
 */
export function RefundFailedChip({ children }: { children: ReactNode }) {
  return (
    <Badge tone="danger" data-refund="failed">
      {children}
    </Badge>
  );
}
