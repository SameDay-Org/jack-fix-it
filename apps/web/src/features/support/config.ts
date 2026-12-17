import { requiredSecret } from "@/lib/public-form/settings";

// The support form's server settings (#644, Vault on #742). Server only.

/**
 * Whether the support page and its form are live: SUPPORT_FORM_ENABLED exactly "true". Off by
 * default: the page is a 404 and its action sends nothing, until the staging check of
 * CLIENT_IP_HEADER passes. The page is built ahead, so a change needs a deploy; the action reads
 * it on every call.
 */
export function supportFormEnabled(): boolean {
  return process.env.SUPPORT_FORM_ENABLED === "true";
}

/**
 * Whether this server holds WEB_SERVICE_KEY (at least 32 characters, as the other public forms
 * require it). Without it the API would not trust the visitor's address for its limits, so the
 * form sends nothing.
 */
export function supportWebKeySet(): boolean {
  try {
    requiredSecret("WEB_SERVICE_KEY");
    return true;
  } catch {
    return false;
  }
}
