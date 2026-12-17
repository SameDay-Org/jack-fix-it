import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import EnglishPage from "@/app/(showcase)/support/page";
import SpanishPage from "@/app/(showcase)/es/support/page";
import { LandingFooter } from "@/features/landing/landing-footer";
import { SiteFooter } from "@/features/showcase/site-footer";
import { SUPPORT_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";
import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";
import { getT } from "@/i18n/server";

import { SUPPORT_TOPICS } from "./fields";
import { supportMetadata } from "./metadata";
import { BEFORE_YOU_WRITE, SupportPage } from "./support-page";

const here = dirname(fileURLToPath(import.meta.url));
const SITE = "https://johngotit.com";
const COPY = { en: en.support, es: es.support } as const;
const LOCALES = ["en", "es"] as const;

beforeEach(() => {
  vi.stubEnv("SUPPORT_FORM_ENABLED", "true");
});

afterEach(() => {
  vi.unstubAllEnvs();
});

/** The page's HTML with its character references turned back into characters. */
async function page(locale: Locale): Promise<string> {
  return renderToStaticMarkup(await SupportPage({ locale }))
    .replace(/&#x27;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

/** The mobile app's labels the page points to. */
function appStrings(locale: Locale): {
  tabs: { account: string };
  account: { menu: { help: string; deleteAccount: string } };
} {
  return JSON.parse(
    readFileSync(join(here, `../../../../mobile/src/i18n/locales/${locale}.json`), "utf8"),
  );
}

describe("the support page (#644)", () => {
  it.each(LOCALES)(
    "%s is a 404 while SUPPORT_FORM_ENABLED is off (Vault on #742)",
    async (locale) => {
      for (const value of ["", "false", "1", "TRUE"]) {
        vi.stubEnv("SUPPORT_FORM_ENABLED", value);
        await expect(SupportPage({ locale }), value).rejects.toMatchObject({
          digest: expect.stringMatching(/^NEXT_HTTP_ERROR_FALLBACK;404/),
        });
      }
    },
  );

  it.each(LOCALES)(
    "%s shows its title, what happens to a message and the address",
    async (locale) => {
      const html = await page(locale);
      const copy = COPY[locale];

      expect(html).toMatch(new RegExp(`^<div lang="${locale}"`));
      expect(html.match(/<h1/g)).toHaveLength(1);
      expect(html).toContain(`>${copy.title}</h1>`);
      expect(html).toContain(copy.intro);
      for (const part of copy.emailLine.split("{{email}}")) expect(html).toContain(part);
      // The support address as a plain link, and no other contact.
      expect([...html.matchAll(/href="(mailto:[^"]*)"/g)].map((match) => match[1])).toEqual([
        "mailto:support@johngotit.com",
      ]);
      expect(html).not.toMatch(/href="tel:/);
    },
  );

  it.each(LOCALES)("%s lists what to check first, in the app's own words", async (locale) => {
    const html = await page(locale);
    const copy = COPY[locale];
    const app = appStrings(locale);

    expect([...html.matchAll(/<h2[^>]*>([^<]+)<\/h2>/g)].map((match) => match[1])).toEqual([
      copy.before.title,
      copy.form.title,
    ]);
    const list = html.slice(html.indexOf("<ul"), html.indexOf("</ul>"));
    expect([...list.matchAll(/<li>([^<]+)<\/li>/g)].map((match) => match[1])).toEqual(
      BEFORE_YOU_WRITE.map((item) => copy.before[item]),
    );
    expect(copy.before.deleteAccount).toContain(
      `${app.tabs.account} > ${app.account.menu.deleteAccount}`,
    );
    expect(copy.before.talkToJohn).toContain(app.account.menu.help);
  });

  it.each(LOCALES)("%s has the form: name, email, topic, message and Send", async (locale) => {
    const html = await page(locale);
    const form = COPY[locale].form;

    for (const [id, label] of [
      ["support-name", form.name],
      ["support-email", form.email],
      ["support-topic", form.topic],
      ["support-message", form.message],
    ]) {
      expect(html).toContain(`<label for="${id}"`);
      expect(html).toMatch(new RegExp(`for="${id}"[^>]*>${label}</label>`));
    }
    const options = [...html.matchAll(/<option value="([^"]*)"[^>]*>([^<]+)<\/option>/g)];
    expect(options.map(([, value]) => value)).toEqual(["", ...SUPPORT_TOPICS]);
    expect(options.map(([, , label]) => label)).toEqual([
      form.topicPlaceholder,
      ...SUPPORT_TOPICS.map((topic) => form.topics[topic]),
    ]);
    expect(html).toContain(`>${form.submit}</button>`);
    expect(html).toContain(form.messageHint.replace("{{max}}", "2000"));
  });

  it.each(LOCALES)(
    "%s posts the form, never a GET, and sends only once its script runs (Vault on #742)",
    async (locale) => {
      const html = await page(locale);
      const [form] = html.match(/<form[^>]*>/) ?? [];
      const [button] = html.match(/<button[^>]*type="submit"[^>]*>/) ?? [];
      const notReady = COPY[locale].form.notReady.replace("{{email}}", "support@johngotit.com");

      // A send before the script would otherwise put what was typed in the address.
      expect(form).toContain('method="post"');
      // In the server's HTML Send is disabled, and a line says why until the script runs: also
      // when scripting is off or the script never arrives (#750), so no noscript is needed.
      expect(button).toMatch(/\sdisabled=""/);
      expect(html).toMatch(new RegExp(`<p[^>]*>${notReady}</p>`));
      expect(html).not.toContain("<noscript");
    },
  );

  it.each([
    ["en", "We got your message. We will reply by email."],
    ["es", "Recibimos tu mensaje. Te responderemos por correo."],
  ] as const)("%s says it was sent without promising an email (#754)", (locale, sent) => {
    // Past the confirmation caps, or when the email provider fails, no confirmation goes out.
    expect(COPY[locale].form.sent).toBe(sent);
    expect(sent).not.toMatch(/confirm|check your email|revisa tu correo/i);
  });

  it.each(LOCALES)(
    "%s keeps the trap field out of sight, of the keyboard and of autofill (Vault on #709)",
    async (locale) => {
      const html = await page(locale);
      // The block around the one field named website.
      const field = html.indexOf('name="website"');
      const trap = html.slice(html.lastIndexOf("<div", field), html.indexOf("</div>", field));

      expect(trap).toMatch(/^<div aria-hidden="true" class="absolute -left-\[9999px\]/);
      const [input] = trap.match(/<input[^>]*>/) ?? [];
      expect(input).toContain('name="website"');
      expect(input).toContain('tabindex="-1"');
      // React writes autoComplete; HTML attribute names are case-insensitive.
      expect(input).toMatch(/autocomplete="off"/i);
      expect(html.match(/name="website"/g)).toHaveLength(1);
    },
  );

  it.each(LOCALES)("%s switches language to the same page", async (locale) => {
    const html = await page(locale);
    const other = locale === "en" ? "es" : "en";
    const header = html.slice(0, html.indexOf("</header>"));
    expect(header).toMatch(new RegExp(`<a hrefLang="${other}"[^>]*href="${SUPPORT_PATHS[other]}"`));
  });

  it("is served at /support and /es/support, each in its language", () => {
    for (const [route, locale] of [
      [EnglishPage, "en"],
      [SpanishPage, "es"],
    ] as const) {
      const element = route();
      expect(element.type).toBe(SupportPage);
      expect(element.props).toEqual({ locale });
    }
  });

  // Not linked until the API's limits fail closed (#714): the footers and the sitemap wait.
  it.each(LOCALES)("%s: neither footer links the page yet (#714)", async (locale) => {
    const t = await getT(locale);
    const footers = [
      renderToStaticMarkup(
        LandingFooter({ t, locale, contact: null, year: 2026, paths: { en: "/", es: "/es" } }),
      ),
      renderToStaticMarkup(SiteFooter({ t, locale, year: 2026 })),
    ];
    for (const footer of footers) {
      expect(footer).not.toContain(`href="${SUPPORT_PATHS.en}"`);
      expect(footer).not.toContain(`href="${SUPPORT_PATHS.es}"`);
    }
  });

  it("renders nothing a visitor typed as HTML: no raw HTML anywhere in the feature", () => {
    const sources = readdirSync(here)
      .filter((file) => file.endsWith(".tsx"))
      .map((file) => readFileSync(join(here, file), "utf8"));
    expect(sources.length).toBeGreaterThan(1);
    for (const source of sources) expect(source).not.toContain("dangerouslySetInnerHTML");
  });
});

describe("the support page's metadata", () => {
  it.each([
    ["en", "Contact support · John Got It", "/support", "/es/support"],
    ["es", "Contacta a soporte · John Got It", "/es/support", "/support"],
  ] as const)(
    "%s has its title, a description and its canonical address",
    async (locale, title, own, twin) => {
      vi.stubEnv("SITE_URL", SITE);
      const metadata = await supportMetadata(locale);
      expect(metadata.title).toBe(title);
      expect(metadata.description).toBe(COPY[locale].description);
      expect(metadata.alternates?.canonical).toBe(own);
      expect(Object.values(metadata.alternates?.languages ?? {})).toContain(twin);
    },
  );

  it.each(LOCALES)(
    "%s is not indexed until the footer links the page (#714, Vault on #742)",
    async (locale) => {
      for (const site of ["", SITE]) {
        vi.stubEnv("SITE_URL", site);
        expect((await supportMetadata(locale)).robots).toEqual({ index: false, follow: false });
      }
    },
  );
});
