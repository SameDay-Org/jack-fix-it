import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LandingFooter } from "@/features/landing/landing-footer";
import { SiteFooter } from "@/features/showcase/site-footer";
import { DELETE_ACCOUNT_PATHS, PRIVACY_PATHS, TERMS_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";
import { legalEn, legalEs } from "@/i18n/locales/legal";
import { getT } from "@/i18n/server";

import { DELETE_STEPS, DeleteAccountPage, REFUSALS, SUPPORT_EMAIL } from "./delete-account-page";
import { deleteAccountMetadata } from "./metadata";

const SITE = "https://johngotit.com";
const COPY = { en: legalEn.deleteAccount, es: legalEs.deleteAccount } as const;
const LOCALES = ["en", "es"] as const;

afterEach(() => {
  vi.unstubAllEnvs();
});

/** The page's HTML with its character references turned back into characters. */
async function page(locale: Locale): Promise<string> {
  return renderToStaticMarkup(await DeleteAccountPage({ locale }))
    .replace(/&#x27;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&");
}

/** Every string of a copy tree, flattened. */
function strings(value: unknown): string[] {
  return typeof value === "string" ? [value] : Object.values(value as object).flatMap(strings);
}

describe("the account deletion page", () => {
  it.each(LOCALES)(
    "%s shows its title, the app steps in order and every section",
    async (locale) => {
      const html = await page(locale);
      const copy = COPY[locale];

      expect(html).toMatch(new RegExp(`^<div lang="${locale}"`));
      expect(html.match(/<h1/g)).toHaveLength(1);
      expect(html).toContain(`>${copy.title}</h1>`);
      const steps = html.slice(html.indexOf("<ol"), html.indexOf("</ol>"));
      // The in-app flow (D19): Account, Delete account, the current password, confirm.
      expect(DELETE_STEPS).toEqual(["open", "account", "choose", "password", "confirm"]);
      expect([...steps.matchAll(/<li>([^<]+)<\/li>/g)].map((match) => match[1])).toEqual(
        DELETE_STEPS.map((step) => copy.steps.items[step]),
      );
      for (const section of [
        copy.steps,
        copy.refused,
        copy.noApp,
        copy.erased,
        copy.kept,
        copy.after,
        copy.dataOnly,
        copy.contact,
        copy.more,
      ]) {
        expect(html).toContain(`>${section.title}</h2>`);
      }
      // Every sentence of the copy is on the page (the email address filled in).
      for (const text of strings(copy).filter((text) => text !== copy.description)) {
        for (const part of text.split("{{email}}")) expect(html).toContain(part);
      }
    },
  );

  it.each(LOCALES)("%s lists every reason the app refuses a deletion for now", async (locale) => {
    const html = await page(locale);
    const reasons = html.slice(
      html.indexOf(COPY[locale].refused.intro),
      html.indexOf(COPY[locale].refused.after),
    );

    expect(REFUSALS.map(([, code]) => code)).toEqual([
      "payment_in_progress",
      "active_job",
      "open_dispute",
      "refund_pending",
      "active_quote",
      "payout_pending",
    ]);
    expect(reasons.match(/<li>/g)).toHaveLength(REFUSALS.length);
    for (const [reason] of REFUSALS) {
      expect(reasons).toContain(`<li>${COPY[locale].refused.items[reason]}</li>`);
    }
  });

  it("names, in English, the reasons the API refuses", () => {
    const items = Object.values(COPY.en.refused.items).join(" ");
    for (const reason of [
      /payment is still being made/,
      /tip/,
      /job is not finished/,
      /dispute is open/,
      /refund has not reached the card/,
      /quote that is still open or being paid/,
      /payout/,
    ]) {
      expect(items).toMatch(reason);
    }
  });

  it.each(LOCALES)("%s gives the support email as its only contact", async (locale) => {
    const html = await page(locale);

    expect(SUPPORT_EMAIL).toBe("support@johngotit.com");
    expect([...html.matchAll(/href="(mailto:[^"]*)"/g)].map((match) => match[1])).toEqual([
      `mailto:${SUPPORT_EMAIL}`,
      `mailto:${SUPPORT_EMAIL}`,
    ]);
    expect(new Set(html.match(/[\w.+-]+@[\w-]+\.[\w.]+/g))).toEqual(new Set([SUPPORT_EMAIL]));
    expect(html).not.toMatch(/href="tel:|\(\d{3}\)|\d{3}[-.\s]\d{3}[-.\s]\d{4}/);
    // The copy names no address of its own: only the one filled in.
    expect(strings(COPY[locale]).join(" ")).not.toContain("@");
    expect(COPY[locale].noApp.body).toContain("{{email}}");
    expect(COPY[locale].contact.body).toContain("{{email}}");
  });

  it.each(LOCALES)("%s states no number of days", async (locale) => {
    expect(await page(locale)).not.toMatch(/\d+\s*(day|días|hour|hora|week|semana)/i);
  });

  it.each(LOCALES)(
    "%s switches language to the same page and links the policies",
    async (locale) => {
      const html = await page(locale);
      const other = locale === "en" ? "es" : "en";
      const header = html.slice(0, html.indexOf("</header>"));
      const article = html.slice(html.indexOf("<article"));

      expect(header).toMatch(
        new RegExp(`<a hrefLang="${other}"[^>]*href="${DELETE_ACCOUNT_PATHS[other]}"`),
      );
      expect(article).toContain(`href="${PRIVACY_PATHS[locale]}"`);
      expect(article).toContain(`href="${TERMS_PATHS[locale]}"`);
    },
  );

  it.each(LOCALES)("%s: both footers link the page", async (locale) => {
    const t = await getT(locale);
    const label = { en: "Delete account", es: "Eliminar cuenta" }[locale];
    const footers = [
      renderToStaticMarkup(
        LandingFooter({ t, locale, contact: null, year: 2026, paths: { en: "/", es: "/es" } }),
      ),
      renderToStaticMarkup(SiteFooter({ t, locale, year: 2026 })),
    ];

    for (const footer of footers) {
      expect(footer).toMatch(new RegExp(`href="${DELETE_ACCOUNT_PATHS[locale]}"[^>]*>${label}<`));
    }
  });
});

describe("the account deletion page's metadata", () => {
  it.each([
    ["en", "Delete your John Got It account", "/delete-account", "/es/delete-account"],
    ["es", "Elimina tu cuenta de John Got It", "/es/delete-account", "/delete-account"],
  ] as const)(
    "%s has its title, a description and its canonical address",
    async (locale, title, own, twin) => {
      vi.stubEnv("SITE_URL", SITE);
      const metadata = await deleteAccountMetadata(locale);

      expect(metadata.title).toBe(title);
      expect(metadata.description).toBe(COPY[locale].description);
      expect(metadata.robots).toBeUndefined();
      expect(metadata.alternates?.canonical).toBe(own);
      expect(metadata.alternates?.languages).toMatchObject({
        [locale === "en" ? "es" : "en"]: twin,
      });
    },
  );
});
