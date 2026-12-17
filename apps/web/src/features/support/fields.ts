import type { components } from "@jack/shared";

import { emailInput } from "@/lib/public-form/email";

import type { SupportField, SupportTopic } from "./types";

// The support form's fields as POST /v1/support/public-tickets takes them (#643), checked the
// same way in the browser and in the server action (a server action is a public endpoint). The
// API stays the authority: these mirror its limits (apps/api/app/modules/support/models.py).

/** The longest name, email and message the API takes. */
export const NAME_MAX_LENGTH = 80;
export const EMAIL_MAX_LENGTH = 254;
export const MESSAGE_MAX_LENGTH = 2000;

/** The topics, in the order the form lists them. */
export const SUPPORT_TOPICS = [
  "account",
  "payment",
  "job",
  "safety",
  "app_problem",
  "other",
] as const satisfies readonly SupportTopic[];

/** The API's body, without the page's language and the trap field. */
type Fields = Pick<
  components["schemas"]["PublicSupportTicketIn"],
  "name" | "email" | "topic" | "message"
>;

export type FieldCheck = { ok: true; fields: Fields } | { ok: false; invalid: SupportField[] };

function topicOf(value: unknown): SupportTopic | null {
  return SUPPORT_TOPICS.find((topic) => topic === value) ?? null;
}

function trimmed(value: unknown, max: number): string | null {
  if (typeof value !== "string") return null;
  const text = value.trim();
  return text.length > 0 && text.length <= max ? text : null;
}

/**
 * The fields as the API takes them (name and message trimmed, email trimmed and lowercased),
 * or the ones that are not right, in the form's order.
 */
export function checkFields(input: {
  name: unknown;
  email: unknown;
  topic: unknown;
  message: unknown;
}): FieldCheck {
  const name = trimmed(input.name, NAME_MAX_LENGTH);
  const typed = emailInput(input.email);
  const email = typed !== null && typed.length <= EMAIL_MAX_LENGTH ? typed : null;
  const topic = topicOf(input.topic);
  const message = trimmed(input.message, MESSAGE_MAX_LENGTH);
  if (name !== null && email !== null && topic !== null && message !== null) {
    return { ok: true, fields: { name, email, topic, message } };
  }
  const invalid: SupportField[] = [];
  if (name === null) invalid.push("name");
  if (email === null) invalid.push("email");
  if (topic === null) invalid.push("topic");
  if (message === null) invalid.push("message");
  return { ok: false, invalid };
}
