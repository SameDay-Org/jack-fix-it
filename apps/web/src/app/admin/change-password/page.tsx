import type { Metadata } from "next";

import { Card, CardDescription } from "@/components/ui/card";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requirePasswordChange } from "@/lib/session";

import { DropKeptPages } from "../kept-pages";
import { changePassword } from "./actions";
import { AMOUNT } from "./change";
import { ChangeForm } from "./change-form";
import { LogoutForm } from "./logout-form";

/** The tab's title is the page's heading: a reader sent here is told where they are. */
export async function generateMetadata(): Promise<Metadata> {
  const user = await requirePasswordChange();
  const t = await getT(toLocale(user.locale));
  return { title: `${t("admin.changePassword.title")} · ${t("brand.name")}` };
}

/**
 * Where an account with a temporary password chooses its own (#857): the only page such an
 * account can open (lib/session.ts sends it here), so it is outside the panel's frame, on the
 * sign-in's card, with a way to sign out. Any other account goes to the panel. A panel page that
 * was read before is not shown again (#1017).
 */
export default async function ChangePasswordPage() {
  const user = await requirePasswordChange();
  const locale = toLocale(user.locale);
  const t = await getT(locale);

  return (
    <main
      lang={locale}
      className="flex min-h-dvh items-center justify-center bg-navy-900 px-4 py-10"
    >
      <DropKeptPages />
      <div className="flex w-full max-w-sm flex-col gap-6">
        <p className="text-center text-2xl font-bold text-white">
          {t("brand.name")} <span className="text-green-500">{t("admin.title")}</span>
        </p>
        <Card className="flex flex-col gap-6 rounded-xl p-8">
          <div className="flex flex-col gap-1">
            <h1 className="text-xl font-bold">{t("admin.changePassword.title")}</h1>
            <CardDescription>{t("admin.changePassword.lead")}</CardDescription>
            <p className="mt-2 text-sm wrap-anywhere">
              {t("admin.changePassword.account", { email: user.email })}
            </p>
          </div>
          <ChangeForm
            action={changePassword.bind(null, user.id)}
            email={user.email}
            text={{
              fields: {
                current_password: {
                  label: t("admin.changePassword.fields.current"),
                  show: t("admin.changePassword.show.current"),
                },
                new_password: {
                  label: t("admin.changePassword.fields.new"),
                  show: t("admin.changePassword.show.new"),
                },
                repeat_password: {
                  label: t("admin.changePassword.fields.repeat"),
                  show: t("admin.changePassword.show.repeat"),
                },
              },
              submit: t("admin.changePassword.submit"),
              submitting: t("admin.changePassword.submitting"),
              errors: {
                current_missing: t("admin.changePassword.errors.current_missing"),
                new_missing: t("admin.changePassword.errors.new_missing"),
                mismatch: t("admin.changePassword.errors.mismatch"),
                wrong_or_expired: t("admin.changePassword.errors.wrong_or_expired"),
                same: t("admin.changePassword.errors.same"),
                too_short: t("admin.changePassword.errors.too_short", { min: AMOUNT }),
                too_long: t("admin.changePassword.errors.too_long", { max: AMOUNT }),
                not_accepted: t("admin.changePassword.errors.not_accepted"),
                rate_limited_in: t("admin.changePassword.errors.rate_limited_in", {
                  minutes: AMOUNT,
                }),
                rate_limited: t("admin.changePassword.errors.rate_limited"),
                unavailable: t("admin.changePassword.errors.unavailable"),
                unconfirmed: t("admin.changePassword.errors.unconfirmed"),
              },
            }}
          />
        </Card>
        <LogoutForm label={t("admin.logout")} />
      </div>
    </main>
  );
}
