import type { Metadata } from "next";
import { cookies } from "next/headers";
import type { ReactNode } from "react";

import { ErrorCopyProvider } from "@/features/site/error-copy";
import { panelErrorCopy } from "@/features/site/error-copy-server";
import { defaultLocale } from "@/i18n/config";
import { getT } from "@/i18n/server";
import { READER_COOKIE } from "@/lib/reader";

import { KeptPages } from "./kept-pages";

export const metadata: Metadata = {
  robots: { index: false, follow: false },
};

/**
 * Every panel route. When the panel's own layout fails (the staff session could not be checked)
 * the staff member's language is unknown: the error screen speaks the panel's default one, as
 * the login does (#462). The rule for the pages that the router keeps is here, above all of them
 * (#1017).
 */
export default async function AdminLayout({ children }: { children: ReactNode }) {
  const t = await getT(defaultLocale);
  const reader = (await cookies()).get(READER_COOKIE)?.value ?? null;
  return (
    <ErrorCopyProvider copy={panelErrorCopy(t)}>
      <KeptPages reader={reader} />
      {children}
    </ErrorCopyProvider>
  );
}
