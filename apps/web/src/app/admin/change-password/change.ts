/*
 * The change of a temporary password (#857), as plain values and functions: what the form and
 * its server action both go by. No React and no server import: the browser takes it as it is.
 */

/** The three passwords the form asks for, by the name each field has. */
export const PASSWORD_FIELDS = ["current_password", "new_password", "repeat_password"] as const;

export type PasswordField = (typeof PASSWORD_FIELDS)[number];

/** Why the form is still open, each with its own sentence (`admin.changePassword.errors`). */
export type ChangeError =
  // Seen before anything is sent to the API.
  | "current_missing"
  | "new_missing"
  | "mismatch"
  // The API's refusals.
  | "wrong_or_expired"
  | "same"
  | "too_short"
  | "too_long"
  | "not_accepted"
  | "rate_limited_in"
  | "rate_limited"
  | "unavailable"
  // No answer came back: the change may have gone through.
  | "unconfirmed";

/**
 * What a refusal says. `amount` is the number in its sentence, when it has one: the characters
 * the API asks for, or the minutes to wait. Never what was typed: this is all the server answers.
 */
export type Refusal = { error: ChangeError; amount: number | null };

/** Where a sentence the page hands to the form leaves room for `amount`. */
export const AMOUNT = "{{amount}}";

/** The field an error is about, which shows it and takes the focus; null for the whole form. */
export const FIELD_OF: Readonly<Record<ChangeError, PasswordField | null>> = {
  current_missing: "current_password",
  wrong_or_expired: "current_password",
  new_missing: "new_password",
  same: "new_password",
  too_short: "new_password",
  too_long: "new_password",
  mismatch: "repeat_password",
  not_accepted: null,
  rate_limited_in: null,
  rate_limited: null,
  unavailable: null,
  unconfirmed: null,
};

/**
 * The fields a refusal empties. The others keep what was typed, in the field and nowhere else:
 * a new password that is too short does not cost typing the temporary one again. A current
 * password that is wrong or expired is of no more use, and too many tries start over.
 */
export function emptiedBy(error: ChangeError): readonly PasswordField[] {
  if (error === "wrong_or_expired") return ["current_password"];
  return error === "rate_limited_in" || error === "rate_limited" ? PASSWORD_FIELDS : [];
}

/** What was typed in a field, exactly: a password is never trimmed. */
export function typedIn(form: FormData, field: PasswordField): string {
  const value = form.get(field);
  return typeof value === "string" ? value : "";
}

/** What is wrong with the form before anything is sent; null when it can be. */
export function problemWith(form: FormData): ChangeError | null {
  if (typedIn(form, "current_password") === "") return "current_missing";
  const chosen = typedIn(form, "new_password");
  if (chosen === "") return "new_missing";
  return chosen === typedIn(form, "repeat_password") ? null : "mismatch";
}
