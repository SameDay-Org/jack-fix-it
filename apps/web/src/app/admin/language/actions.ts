"use server";

import { revalidatePath } from "next/cache";

import { locales, type Locale } from "@/i18n/config";
import { apiPatch } from "@/lib/api";
import { PANEL_PATH, staffActionAuth } from "@/lib/session";

/** `failed` when the API did not take the change: the panel stays in the language it had. */
export type LanguageState = { failed: boolean };

function isLocale(value: unknown): value is Locale {
  return locales.some((locale) => locale === value);
}

/**
 * Sets the panel's language for the signed-in staff member: the account's own `locale`
 * (PATCH /v1/auth/me), so it follows them to any browser. A server action is a public
 * endpoint: it takes the session from `staffActionAuth()` and sends only a language the
 * panel has.
 */
export async function setLanguage(
  _previous: LanguageState,
  form: FormData,
): Promise<LanguageState> {
  const locale = form.get("locale");
  if (!isLocale(locale)) return { failed: true };
  const auth = await staffActionAuth();
  try {
    await apiPatch("/v1/auth/me", { locale }, auth);
  } catch {
    return { failed: true };
  }
  // Every panel page is written in the account's language.
  revalidatePath(PANEL_PATH, "layout");
  return { failed: false };
}
