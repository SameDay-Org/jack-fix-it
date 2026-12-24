import { notFound } from "next/navigation";
import type { ReactNode } from "react";

import { requireStaff } from "@/lib/session";

/**
 * The team's page is an admin's (#857). To an agent it is any address the site does not have: this
 * is above the page's loading view, so the answer is a real 404 and nothing of the page shows
 * first. The page asks again, since a layout is not drawn again on every visit.
 */
export default async function AgentsLayout({ children }: { children: ReactNode }) {
  if ((await requireStaff()).role !== "admin") notFound();
  return children;
}
