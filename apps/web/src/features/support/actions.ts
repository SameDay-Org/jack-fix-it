"use server";

import { headers } from "next/headers";

import { locales } from "@/i18n/config";
import { ApiError } from "@/lib/api";
import { forwardingHeaders } from "@/lib/public-form/visitor";

import { createPublicTicket } from "./api-client";
import { supportFormEnabled, supportWebKeySet } from "./config";
import { checkFields } from "./fields";
import type { SupportError, SupportInput, SupportResult } from "./types";

// The support form's server action (#644). A public endpoint, reachable by a direct POST: it
// checks every field again. Nothing a visitor typed is logged, and no API code or message
// reaches the page: only one of the form's own outcomes.

function sendError(error: unknown): SupportError {
  if (!(error instanceof ApiError)) return "unavailable"; // network or configuration
  if (error.status === 422) return "invalid";
  if (error.status === 429) return "rate_limited";
  // Anything else, a refused key included, is not the visitor's to fix. The route never refuses
  // a key (a wrong one only counts this server's own address), so there is no 401 to name.
  return "unavailable";
}

/**
 * Sends the message to the team: `POST /v1/support/public-tickets` with the visitor's address
 * and the web key. The hidden trap field goes as typed: the API answers a filled one as usual
 * and stores nothing, and it still counts toward the limits. Off (SUPPORT_FORM_ENABLED), it sends
 * nothing; without this server's key, neither.
 */
export async function sendSupportMessage(input: SupportInput): Promise<SupportResult> {
  if (!supportFormEnabled()) return { kind: "error", error: "unavailable" };
  if (!supportWebKeySet()) {
    // A setup problem, not the visitor's: no send without the key. No detail.
    console.error("support_web_key_missing");
    return { kind: "error", error: "unavailable" };
  }
  if (typeof input?.website !== "string") return { kind: "error", error: "invalid" };
  const check = checkFields(input);
  if (!check.ok) return { kind: "error", error: "invalid" };
  const locale = locales.find((value) => value === input.locale) ?? "en";
  try {
    await createPublicTicket(
      { ...check.fields, website: input.website, locale },
      forwardingHeaders(await headers()),
    );
    return { kind: "sent" };
  } catch (error) {
    return { kind: "error", error: sendError(error) };
  }
}
