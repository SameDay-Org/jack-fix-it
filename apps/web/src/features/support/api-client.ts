import type { components } from "@jack/shared";

import { apiPost } from "@/lib/api";

// The support form's one door to the API (#643): `POST /v1/support/public-tickets`. The answer
// is the ticket's id, status and date; the form needs none of it.

export const PUBLIC_TICKETS_PATH = "/v1/support/public-tickets";

export type PublicTicket = components["schemas"]["PublicSupportTicketIn"];

/**
 * Opens a ticket for the team. `forwarding` carries the web service's key and the visitor's
 * address (lib/public-form/visitor.ts), made on this server only: the API limits tickets per
 * address. Throws ApiError on a refusal.
 */
export async function createPublicTicket(body: PublicTicket, forwarding: Headers): Promise<void> {
  await apiPost(PUBLIC_TICKETS_PATH, body, { headers: forwarding });
}
