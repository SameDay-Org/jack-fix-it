import type { TFunction } from "i18next";
import Link from "next/link";
import type { ReactNode } from "react";

import { HtmlLang } from "@/features/site/html-lang";
import { LanguageToggle } from "@/features/site/language-toggle";
import { LANDING_PATHS } from "@/features/site/routes";
import { CONTAINER, FOCUS_ON_LIGHT, FOCUS_ON_NAVY } from "@/features/site/ui";
import { Wordmark } from "@/features/site/wordmark";
import type { Locale } from "@/i18n/config";
import { cn } from "@/lib/utils";

/** The page's title, and each section's. */
export const LEGAL_TITLE =
  "text-[clamp(2rem,4vw+1rem,3.25rem)] leading-[1.08] font-extrabold tracking-tight text-balance text-navy-900 [word-spacing:0.1em]";
export const LEGAL_HEADING =
  "mt-2 text-2xl leading-tight font-extrabold tracking-tight text-balance sm:text-[1.75rem]";
/** A link inside the text. */
export const LEGAL_LINK = cn(
  "rounded-pill font-bold text-green-700 underline underline-offset-4",
  FOCUS_ON_LIGHT,
);

/**
 * The frame of the legal pages (#638) and the account deletion page: the navy header with the
 * wordmark (home, in the page's language) and the language toggle to the same page, then the
 * text in one readable column. Static, rendered on the server.
 */
export function LegalShell({
  t,
  locale,
  paths,
  children,
}: {
  t: TFunction;
  locale: Locale;
  paths: Record<Locale, string>;
  children: ReactNode;
}) {
  return (
    <div lang={locale} className="flex min-h-dvh flex-col bg-gray-50">
      <HtmlLang locale={locale} />
      <header className="bg-navy-900 text-white">
        <div className={cn(CONTAINER, "flex h-16 items-center justify-between gap-4")}>
          <Link
            href={LANDING_PATHS[locale]}
            prefetch={false}
            className={cn("rounded-pill text-xl font-extrabold tracking-tight", FOCUS_ON_NAVY)}
          >
            <Wordmark name={t("brand.name")} />
          </Link>
          <LanguageToggle t={t} locale={locale} paths={paths} />
        </div>
      </header>
      <main className={cn(CONTAINER, "flex-1 py-12 sm:py-16")}>
        <article className="flex max-w-3xl flex-col gap-4 text-base leading-relaxed text-gray-500 sm:text-lg">
          {children}
        </article>
      </main>
    </div>
  );
}
