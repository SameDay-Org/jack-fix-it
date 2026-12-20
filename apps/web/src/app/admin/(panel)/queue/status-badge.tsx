import type { ReactNode } from "react";

import { Badge, type BadgeTone } from "@/components/panel/badge";

import type { RequestStatus } from "./queue";

// A request still waiting on the BDC asks for attention (the amber fill, ink on it), one
// moving through pros and quotes is under way, a finished one is quiet.
const TONE: Record<RequestStatus, BadgeTone> = {
  received: "warning",
  reviewing: "warning",
  finding_pro: "info",
  quote_ready: "info",
  accepted: "info",
  expired: "neutral",
  cancelled: "neutral",
};

export function StatusBadge({ status, children }: { status: RequestStatus; children: ReactNode }) {
  return <Badge tone={TONE[status]}>{children}</Badge>;
}
