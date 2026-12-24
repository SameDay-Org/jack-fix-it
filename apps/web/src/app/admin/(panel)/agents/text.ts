import type { TFunction } from "i18next";

import { locales } from "@/i18n/config";

import { AMOUNT } from "../../change-password/change";
import { type AgentError, NAME, REASON_MAX_LENGTH } from "./agents";

// The words the page hands to its controls, in the staff member's language. A sentence about
// someone leaves room for their name (`fill`): one set of words serves every row.

/** `asked`: a request nobody answered is spoken of in the words of what it asked for. */
function errors(t: TFunction, asked: "create" | "password" | "status"): Record<AgentError, string> {
  return {
    first_name: t("admin.agents.errors.first_name"),
    last_name: t("admin.agents.errors.last_name"),
    email: t("admin.agents.errors.email"),
    temporary_password: t("admin.agents.errors.temporary_password"),
    email_taken: t("admin.agents.errors.email_taken"),
    too_short: t("admin.agents.errors.too_short", { amount: AMOUNT }),
    too_long: t("admin.agents.errors.too_long", { amount: AMOUNT }),
    not_accepted: t("admin.agents.errors.not_accepted"),
    forbidden: t("admin.agents.errors.forbidden"),
    not_found: t("admin.agents.errors.not_found"),
    already_inactive: t("admin.agents.errors.already_inactive", { name: NAME }),
    already_active: t("admin.agents.errors.already_active", { name: NAME }),
    unavailable: t("admin.agents.errors.unavailable"),
    unconfirmed: t(`admin.agents.errors.unconfirmed.${asked}`),
  };
}

const copying = (t: TFunction) => ({
  copied: t("admin.agents.password.copied"),
  /** Said with the password selected, for the person to copy it. */
  copyFailed: t("admin.agents.password.copyFailed"),
  /** Said to someone who has gone on to something else: nothing is selected under them. */
  notCopied: t("admin.agents.password.notCopied"),
});

const passwordField = (t: TFunction) => ({
  ...copying(t),
  label: t("admin.agents.password.label"),
  /** Names the button that shows what is typed. */
  show: t("admin.agents.password.show"),
  generate: t("admin.agents.password.generate"),
  /** Said once a password was generated: it shows, and is never read out. */
  generated: t("admin.agents.password.generated"),
  copy: t("admin.agents.password.copy"),
});
export type PasswordFieldText = ReturnType<typeof passwordField>;

const handover = (t: TFunction) => ({
  ...copying(t),
  login: t("admin.agents.columns.email"),
  password: t("admin.agents.password.label"),
  /** This is the one time the password shows. */
  once: t("admin.agents.handover.once"),
  copy: t("admin.agents.handover.copy"),
  done: t("admin.agents.handover.done"),
});
export type HandoverText = ReturnType<typeof handover>;

export const createText = (t: TFunction) => ({
  title: t("admin.agents.title"),
  description: t("admin.agents.subtitle"),
  /** The button that opens the form, and the form's heading. */
  open: t("admin.agents.create.open"),
  firstName: t("admin.agents.create.firstName"),
  lastName: t("admin.agents.create.lastName"),
  email: t("admin.agents.columns.email"),
  /** What the address is for, a sentence each. */
  emailHelp: [t("admin.agents.create.emailHelp"), t("admin.agents.mailbox")],
  language: t("admin.agents.create.language"),
  languageHelp: t("admin.agents.create.languageHelp"),
  languages: locales.map((value) => ({ value, name: t(`site.language.${value}`) })),
  passwordField: passwordField(t),
  submit: t("admin.agents.create.submit"),
  submitting: t("admin.agents.create.submitting"),
  cancel: t("admin.agents.cancel"),
  errors: errors(t, "create"),
  made: t("admin.agents.create.done"),
  share: t("admin.agents.create.share"),
  handover: handover(t),
});
export type CreateAgentText = ReturnType<typeof createText>;

export const columnsText = (t: TFunction) => ({
  person: t("admin.agents.columns.person"),
  email: t("admin.agents.columns.email"),
  role: t("admin.agents.columns.role"),
  status: t("admin.agents.columns.status"),
  password: t("admin.agents.columns.password"),
});

export function rowText(t: TFunction) {
  const about = { name: NAME };
  return {
    columns: columnsText(t),
    you: t("admin.agents.you"),
    roles: { agent: t("admin.roles.agent"), admin: t("admin.roles.admin") },
    status: { active: t("admin.agents.status.active"), off: t("admin.agents.status.off") },
    passwords: {
      own: t("admin.agents.passwords.own"),
      temporary: t("admin.agents.passwords.temporary"),
      temporary_expired: t("admin.agents.passwords.temporary_expired"),
      invite_pending: t("admin.agents.passwords.invite_pending"),
      invite_expired: t("admin.agents.passwords.invite_expired"),
      none: t("admin.agents.passwords.none"),
    },
    manage: t("admin.agents.manage"),
    mailbox: t("admin.agents.mailbox"),
    passwordField: passwordField(t),
    setPassword: {
      action: t("admin.agents.setPassword.action"),
      title: t("admin.agents.setPassword.title", about),
      effect: t("admin.agents.setPassword.effect", about),
      staysDeactivated: t("admin.agents.setPassword.staysDeactivated"),
      submit: t("admin.agents.setPassword.submit"),
      done: t("admin.agents.setPassword.done", about),
      share: t("admin.agents.setPassword.share"),
      stillDeactivated: t("admin.agents.setPassword.stillDeactivated", about),
      errors: errors(t, "password"),
    },
    handover: handover(t),
    deactivate: {
      action: t("admin.agents.deactivate.action"),
      title: t("admin.agents.deactivate.title", about),
      effect: t("admin.agents.deactivate.effect", about),
      submit: t("admin.agents.deactivate.submit"),
      done: t("admin.agents.deactivate.done", about),
    },
    reactivate: {
      action: t("admin.agents.reactivate.action"),
      title: t("admin.agents.reactivate.title", about),
      /** Before the press, by what works again with it (`passwordBack`). */
      effect: {
        own: t("admin.agents.reactivate.effect.own", about),
        temporary: t("admin.agents.reactivate.effect.temporary", about),
        none: t("admin.agents.reactivate.effect.none", about),
      },
      submit: t("admin.agents.reactivate.submit"),
      done: t("admin.agents.reactivate.done", about),
      /** After it: what works now, and what to do about it. */
      now: {
        own: t("admin.agents.reactivate.now.own"),
        temporary: t("admin.agents.reactivate.now.temporary"),
        none: t("admin.agents.reactivate.now.none"),
      },
      later: t("admin.agents.reactivate.later"),
    },
    reason: {
      label: t("admin.agents.reason.label"),
      hint: t("admin.agents.reason.hint", { max: REASON_MAX_LENGTH }),
    },
    saving: t("admin.agents.saving"),
    cancel: t("admin.agents.cancel"),
    errors: errors(t, "status"),
  };
}
export type AgentRowText = ReturnType<typeof rowText>;
