import type { components } from "@jack/shared";

import type { Locale } from "@/i18n/config";

/** What a ticket is about, as the API takes it. */
export type SupportTopic = components["schemas"]["TicketTopic"];

/** The fields a person fills in; each refused one has its own words. */
export type SupportField = "name" | "email" | "topic" | "message";

/** Why a message did not go: the API refused the fields, too many from here, or anything else. */
export type SupportError = "invalid" | "rate_limited" | "unavailable";

export type SupportResult = { kind: "sent" } | { kind: "error"; error: SupportError };

/** What the form sends: the fields as typed, the hidden trap field and the page's language. */
export type SupportInput = {
  name: string;
  email: string;
  topic: string;
  message: string;
  website: string;
  locale: Locale;
};

/** The form's words, resolved on the server in the page's language. */
export type SupportFormText = {
  title: string;
  name: string;
  email: string;
  topic: string;
  topicPlaceholder: string;
  topics: Record<SupportTopic, string>;
  message: string;
  messageHint: string;
  submit: string;
  /**
   * Shown until the form's script runs: while it loads, and for good if scripting is off or the
   * script never arrives (Send stays disabled then).
   */
  notReady: string;
  sending: string;
  sent: string;
  honeypot: string;
  fieldErrors: Record<SupportField, string>;
  errors: Record<SupportError, string>;
};
