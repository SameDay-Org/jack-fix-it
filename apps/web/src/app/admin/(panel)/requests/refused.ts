import { useSyncExternalStore } from "react";

import { markRequests } from "../agents/mark";
import { REQUESTS_PATH } from "../queue/queue";
import type { OpsError } from "./ops";

/** The refusals that are about who was chosen: they would be the same on any request. */
const ABOUT_THEM: readonly (OpsError | null)[] = [
  "assignee_lacks_permission",
  "assignee_not_staff",
];

/**
 * Whom the API has refused a follow-up for (#726), with the mark of this browser's requests from
 * then on (`mark.ts`). A list that was asked for before that does not know: neither one that is
 * drawn after it, nor the one that Back brings with its card. For as long as the page's script
 * lives, so on every card. The server never writes here.
 */
let refused: ReadonlyMap<string, number> = new Map();
const NONE: typeof refused = new Map();
const forms = new Set<() => void>();
const listen = (form: () => void) => {
  forms.add(form);
  return () => void forms.delete(form);
};

/** Keeps whom a follow-up was sent with, if that is why it was refused. */
export function keepRefused(error: OpsError | null, assignee: FormDataEntryValue | null): void {
  if (!ABOUT_THEM.includes(error) || typeof assignee !== "string") return;
  refused = new Map(refused).set(assignee, markRequests(REQUESTS_PATH));
  forms.forEach((form) => form());
}

/** Whether someone was refused after a list with this mark was asked for: they may be in it. */
export function useRefusedSince(mark: number): (id: string) => boolean {
  const all = useSyncExternalStore(
    listen,
    () => refused,
    () => NONE,
  );
  return (id) => (all.get(id) ?? 0) > mark;
}
