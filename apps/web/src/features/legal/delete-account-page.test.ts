import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LandingFooter } from "@/features/landing/landing-footer";
import { SiteFooter } from "@/features/showcase/site-footer";
import { DELETE_ACCOUNT_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";
import { legalEn, legalEs } from "@/i18n/locales/legal";
import { getT } from "@/i18n/server";

import {
  DELETE_STEPS,
  DELETION_SUBJECT,
  DeleteAccountPage,
  SUPPORT_EMAIL,
} from "./delete-account-page";
import { deleteAccountMetadata } from "./metadata";

const here = dirname(fileURLToPath(import.meta.url));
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

/** The mobile app's strings the steps name (the in-app deletion, #641). */
function appStrings(locale: Locale): {
  tabs: { account: string };
  account: { menu: { deleteAccount: string }; delete: { password: string; confirm: string } };
} {
  return JSON.parse(
    readFileSync(join(here, `../../../../mobile/src/i18n/locales/${locale}.json`), "utf8"),
  );
}

/** Every string of a copy tree, flattened. */
function strings(value: unknown): string[] {
  return typeof value === "string" ? [value] : Object.values(value as object).flatMap(strings);
}

describe("the account deletion page", () => {
  it.each(LOCALES)("%s shows its title, the app steps in order, then the email", async (locale) => {
    const html = await page(locale);
    const copy = COPY[locale];

    expect(html).toMatch(new RegExp(`^<div lang="${locale}"`));
    expect(html.match(/<h1/g)).toHaveLength(1);
    expect(html).toContain(`>${copy.title}</h1>`);
    // Two sections: the steps in the app, then the email, at the end.
    expect([...html.matchAll(/<h2[^>]*>([^<]+)<\/h2>/g)].map((match) => match[1])).toEqual([
      copy.steps.title,
      copy.email.title,
    ]);
    // The in-app flow (#641): Account, Delete account, the current password, the button.
    expect(DELETE_STEPS).toEqual(["open", "account", "choose", "password", "confirm"]);
    const steps = html.slice(html.indexOf("<ol"), html.indexOf("</ol>"));
    expect([...steps.matchAll(/<li>([^<]+)<\/li>/g)].map((match) => match[1])).toEqual(
      DELETE_STEPS.map((step) => copy.steps.items[step]),
    );
    expect(html.indexOf("mailto:")).toBeGreaterThan(html.indexOf("</ol>"));
    // Every sentence of the copy is on the page, the address and subject filled in.
    for (const text of strings(copy).filter((text) => text !== copy.description)) {
      const filled = text.replace("{{subject}}", DELETION_SUBJECT);
      for (const part of filled.split("{{email}}")) expect(html).toContain(part);
    }
  });

  it.each(LOCALES)("%s gives the support email as its only contact", async (locale) => {
    const html = await page(locale);

    expect(SUPPORT_EMAIL).toBe("support@johngotit.com");
    expect([...html.matchAll(/href="(mailto:[^"]*)"/g)].map((match) => match[1])).toEqual([
      "mailto:support@johngotit.com?subject=Account%20deletion",
    ]);
    expect(new Set(html.match(/[\w.+-]+@[\w-]+\.[\w.]+/g))).toEqual(new Set([SUPPORT_EMAIL]));
    expect(html).not.toMatch(/href="tel:|\(\d{3}\)|\d{3}[-.\s]\d{3}[-.\s]\d{4}/);
    // The copy names no address of its own: only the one filled in.
    expect(strings(COPY[locale]).join(" ")).not.toContain("@");
    expect(COPY[locale].email.body).toContain("{{email}}");
    expect(COPY[locale].email.body).toContain("“{{subject}}”");
  });

  it.each(LOCALES)(
    "%s names the app's own labels: the tab, the row, the field and the button",
    (locale) => {
      const app = appStrings(locale);
      const items = COPY[locale].steps.items;

      expect(items.account).toContain(app.tabs.account);
      expect(items.choose).toContain(app.account.menu.deleteAccount);
      expect(items.password.toLowerCase()).toContain(app.account.delete.password.toLowerCase());
      expect(items.confirm).toContain(app.account.delete.confirm);
    },
  );

  it.each([
    ["en", /the email address and the full name on your account/],
    ["es", /el correo y el nombre completo de tu cuenta/],
  ] as const)("%s asks for the account's email and full name", (locale, ask) => {
    expect(COPY[locale].email.body).toMatch(ask);
  });

  it.each(LOCALES)("%s promises no time", async (locale) => {
    const text = (await page(locale)).replace(/<[^>]+>/g, " ");
    expect(text).toContain(COPY[locale].email.title);
    expect(text).not.toMatch(
      /\d|within|short time|soon|hours?\b|days?\b|dentro de|poco tiempo|pronto|horas?\b|días?\b/i,
    );
  });

  it.each(LOCALES)("%s switches language to the same page", async (locale) => {
    const html = await page(locale);
    const other = locale === "en" ? "es" : "en";
    const header = html.slice(0, html.indexOf("</header>"));

    expect(header).toMatch(
      new RegExp(`<a hrefLang="${other}"[^>]*href="${DELETE_ACCOUNT_PATHS[other]}"`),
    );
  });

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
