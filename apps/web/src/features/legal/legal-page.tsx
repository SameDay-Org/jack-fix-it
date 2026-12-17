import Link from "next/link";
import type { ReactNode } from "react";

import { defaultLocale, type Locale } from "@/i18n/config";
import { getT } from "@/i18n/server";

import { LEGAL_PATHS, type LegalDocument, formatEffectiveDate, legalText } from "./documents";
import { LEGAL_HEADING, LEGAL_LINK, LEGAL_TITLE, LegalShell } from "./legal-shell";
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
        <h2 key={index} className={LEGAL_HEADING}>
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
  const text = legalText(t, document);
  const paths = LEGAL_PATHS[document];

  return (
    <LegalShell t={t} locale={locale} paths={paths}>
      <h1 className={LEGAL_TITLE}>{text.title}</h1>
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
            className={LEGAL_LINK}
          >
            {t("showcase.legal.readEnglish")}
          </Link>
        </p>
      )}
      {text.blocks.map(block)}
    </LegalShell>
  );
}
