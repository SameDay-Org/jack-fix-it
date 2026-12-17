import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LandingFooter } from "@/features/landing/landing-footer";
import { SiteFooter } from "@/features/showcase/site-footer";
import type { Locale } from "@/i18n/config";
import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";
import { getT } from "@/i18n/server";

import { LEGAL_DOCUMENTS, LEGAL_PATHS, formatEffectiveDate, legalText } from "./documents";
import { LegalPage } from "./legal-page";
import { legalMetadata } from "./metadata";

const SITE = "https://johngotit.com";
const CATALOGS = { en, es } as const;

afterEach(() => {
  vi.unstubAllEnvs();
});

/** The page's HTML with its character references turned back into characters. */
function decoded(html: string): string {
  return html
    .replace(/&#x27;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

async function page(locale: Locale, document: (typeof LEGAL_DOCUMENTS)[number]) {
  return decoded(renderToStaticMarkup(await LegalPage({ locale, document })));
}

const CASES = LEGAL_DOCUMENTS.flatMap((document) =>
  (["en", "es"] as const).map((locale) => [locale, document] as const),
);

describe("the legal pages (#638)", () => {
  it.each(CASES)(
    "%s %s shows the whole text, as HTML, under its title",
    async (locale, document) => {
      const html = await page(locale, document);
      const text = legalText(await getT(locale), document);
      const sections = text.blocks.filter((block) => block.kind === "heading");

      expect(html).toMatch(new RegExp(`^<div lang="${locale}"`));
      expect(html.match(/<h1/g)).toHaveLength(1);
      expect(html).toMatch(new RegExp(`<h1[^>]*>${text.title}</h1>`));
      expect(html.match(/<h2/g)).toHaveLength(sections.length);
      for (const section of sections) expect(html).toContain(`>${section.text}</h2>`);
      // The numbered rules are bold, and no Markdown is left in the page.
      expect(html).toMatch(/<strong[^>]*>2\.1 [^<]+<\/strong>/);
      expect(html).not.toMatch(/\*\*|^#|\n#|<p>- /);
      // The text's own line about "the date shown in the app" gives way to the page's date.
      expect(html).not.toMatch(/date shown in the app|fecha que se muestra en la app/);
    },
  );

  it.each(CASES)(
    "%s %s states its version and effective date at the top",
    async (locale, document) => {
      const html = await page(locale, document);
      const { version, effectiveDate } = legalText(await getT(locale), document);
      const date = formatEffectiveDate(effectiveDate, locale);
      const label = { en: `Version ${version}`, es: `Versión ${version}` }[locale];
      const effective = { en: `Effective ${date}`, es: `Vigente desde el ${date}` }[locale];

      const top = html.slice(html.indexOf("</h1>"), html.indexOf("<h2"));
      expect(top).toContain(label);
      expect(top).toContain(effective);
    },
  );

  it.each(LEGAL_DOCUMENTS)(
    "%s in Spanish says the English controls, and links to it",
    async (document) => {
      const spanish = await page("es", document);
      const english = await page("en", document);
      const top = spanish.slice(spanish.indexOf("</h1>"), spanish.indexOf("<h2"));

      expect(top).toContain(
        "Esta es una traducción del original en inglés. Si los dos textos difieren, prevalece la versión en inglés.",
      );
      expect(top).toMatch(
        new RegExp(`<a[^>]*href="${LEGAL_PATHS[document].en}"[^>]*>Leer la versión en inglés</a>`),
      );
      expect(english).not.toContain("This is a translation");
    },
  );

  it.each(CASES)("%s %s switches language to the same document", async (locale, document) => {
    const html = await page(locale, document);
    const other = locale === "en" ? "es" : "en";

    const header = html.slice(0, html.indexOf("</header>"));

    expect(header).toMatch(
      new RegExp(`<a hrefLang="${other}"[^>]*href="${LEGAL_PATHS[document][other]}"`),
    );
    // The wordmark leads home, in the page's language.
    expect(header).toMatch(new RegExp(`<a[^>]*href="${{ en: "/", es: "/es" }[locale]}">John`));
  });
});

describe("the privacy policy on support messages (#712)", () => {
  it.each([
    [
      "en",
      [
        "Support form:",
        "without an account, we collect your name, your e-mail address, and your message",
        "We use them only to answer you, and only our support team sees them.",
        "We keep them until you ask us to delete them, or for as long as the law requires.",
        "To ask, write to support@johngotit.com.",
      ],
      "Version privacy-v2",
    ],
    [
      "es",
      [
        "Formulario de soporte:",
        "sin una cuenta, recopilamos su nombre, su dirección de correo electrónico y su mensaje",
        "Los usamos solo para responderle, y solo nuestro equipo de soporte los ve.",
        "Los conservamos hasta que nos pida eliminarlos, o durante el tiempo que exija la ley.",
        "Para pedirlo, escriba a support@johngotit.com.",
      ],
      "Versión privacy-v2",
    ],
  ] as const)(
    "%s says what the form collects, why, who sees it, how long and how to ask for deletion",
    async (locale, sentences, version) => {
      const text = (await page(locale, "privacy")).replace(/<[^>]+>/g, "");

      for (const sentence of sentences) expect(text).toContain(sentence);
      // The version is kept on purpose: a new one would ask every user to accept again.
      expect(text).toContain(version);
    },
  );
});

describe("the legal pages' metadata (#638)", () => {
  it.each([
    ["en", "terms", "Terms of Service · John Got It", "/terms", "/es/terms"],
    ["en", "privacy", "Privacy Policy · John Got It", "/privacy", "/es/privacy"],
    ["en", "proAgreement", "Pro Agreement · John Got It", "/pro-agreement", "/es/pro-agreement"],
    ["es", "terms", "Términos de servicio · John Got It", "/es/terms", "/terms"],
    ["es", "privacy", "Política de privacidad · John Got It", "/es/privacy", "/privacy"],
    [
      "es",
      "proAgreement",
      "Acuerdo para profesionales · John Got It",
      "/es/pro-agreement",
      "/pro-agreement",
    ],
  ] as const)(
    "%s %s has its title, a description and its canonical address",
    async (locale, document, title, own, twin) => {
      vi.stubEnv("SITE_URL", SITE);
      const metadata = await legalMetadata(locale, document);

      expect(metadata.title).toBe(title);
      expect(metadata.description).toBe(CATALOGS[locale].showcase.legal[document].description);
      expect(metadata.robots).toBeUndefined();
      expect(String(metadata.metadataBase)).toBe(`${SITE}/`);
      expect(metadata.alternates?.canonical).toBe(own);
      expect(metadata.alternates?.languages).toMatchObject({
        [locale === "en" ? "es" : "en"]: twin,
      });
    },
  );

  it("names no address without SITE_URL", async () => {
    vi.stubEnv("SITE_URL", "");
    const metadata = await legalMetadata("en", "terms");

    expect(metadata).not.toHaveProperty("alternates");
    expect(metadata.title).toBe("Terms of Service · John Got It");
  });
});

describe("the footers' legal links (#638)", () => {
  it.each(["en", "es"] as const)("%s: both footers link the three documents", async (locale) => {
    const t = await getT(locale);
    const footers = [
      renderToStaticMarkup(
        LandingFooter({ t, locale, contact: null, year: 2026, paths: { en: "/", es: "/es" } }),
      ),
      renderToStaticMarkup(SiteFooter({ t, locale, year: 2026 })),
    ];

    for (const footer of footers) {
      for (const document of LEGAL_DOCUMENTS) {
        expect(footer).toContain(`href="${LEGAL_PATHS[document][locale]}"`);
      }
    }
  });
});
