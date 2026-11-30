import Link from "next/link";
import type { ReactNode } from "react";

import { HtmlLang } from "@/features/site/html-lang";
import { LanguageToggle } from "@/features/site/language-toggle";
import { LANDING_PATHS } from "@/features/site/routes";
import { CONTAINER, FOCUS_ON_LIGHT, FOCUS_ON_NAVY } from "@/features/site/ui";
import { Wordmark } from "@/features/site/wordmark";
import { defaultLocale, type Locale } from "@/i18n/config";
import { getT } from "@/i18n/server";
import { cn } from "@/lib/utils";

import { LEGAL_PATHS, type LegalDocument, formatEffectiveDate, legalText } from "./documents";
import type { Block, Inline } from "./markdown";

function inlines(content: Inline[]): ReactNode[] {
  return content.map((run, index) =>
    run.strong ? (
      <strong key={index} className="font-bold text-navy-900">
        {run.text}
      </strong>
    ) : (
      run.text
    ),
  );
}

function block(item: Block, index: number): ReactNode {
  switch (item.kind) {
    case "heading":
      // The text's own title is the page's h1, above; inside the body a `#` would be a second one.
      if (item.level === 1) throw new Error(`A second title in a legal text: ${item.text}`);
      return (
        <h2
          key={index}
          className="mt-2 text-2xl leading-tight font-extrabold tracking-tight text-balance sm:text-[1.75rem]"
        >
          {item.text}
        </h2>
      );
    case "paragraph":
      return <p key={index}>{inlines(item.content)}</p>;
    case "list":
      return (
        <ul key={index} className="flex list-disc flex-col gap-2 pl-6">
          {item.items.map((entry, entryIndex) => (
            <li key={entryIndex}>{inlines(entry)}</li>
          ))}
        </ul>
      );
    case "rule":
      return <hr key={index} className="my-6 border-navy-900/10" />;
  }
}

/**
 * A legal document's page (#638): the published text, in the page's language, with its version
 * and effective date at the top. The Spanish text is a translation, and says the English
 * controls. Static, rendered on the server, readable without JavaScript.
 */
export async function LegalPage({ locale, document }: { locale: Locale; document: LegalDocument }) {
  const t = await getT(locale);
  const text = legalText(document, locale);
  const paths = LEGAL_PATHS[document];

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
          <h1 className="text-[clamp(2rem,4vw+1rem,3.25rem)] leading-[1.08] font-extrabold tracking-tight text-balance text-navy-900 [word-spacing:0.1em]">
            {text.title}
          </h1>
          <p className="text-base font-semibold text-navy-900">
            {t("showcase.legal.version", { version: text.version })}
            <span aria-hidden> · </span>
            {t("showcase.legal.effective", {
              date: formatEffectiveDate(text.effectiveDate, locale),
            })}
          </p>
          {locale === defaultLocale ? null : (
            <p className="rounded-md border border-navy-900/10 bg-white p-4 text-base">
              {t("showcase.legal.translation")}{" "}
              <Link
                href={paths[defaultLocale]}
                prefetch={false}
                hrefLang={defaultLocale}
                className={cn(
                  "rounded-pill font-bold text-green-700 underline underline-offset-4",
                  FOCUS_ON_LIGHT,
                )}
              >
                {t("showcase.legal.readEnglish")}
              </Link>
            </p>
          )}
          {text.blocks.map(block)}
        </article>
      </main>
    </div>
  );
}
