import type { components } from "@jack/shared";

/** What an admin turns on or off for each agent (#723). An admin has every one, by their role. */
export type Permission = components["schemas"]["Permission"];

/** Every one, in the sidebar's order of what it opens. One the API adds does not compile until here. */
const EVERY = {
  manage_requests: true,
  approve_pros: true,
  review_documents: true,
  edit_pro_fee: true,
  support_chat: true,
  resolve_disputes: true,
  financial_actions: true,
} as const satisfies Record<Permission, true>;

export const PERMISSIONS = Object.keys(EVERY) as Permission[];

export function isPermission(value: unknown): value is Permission {
  return typeof value === "string" && Object.hasOwn(EVERY, value);
}
