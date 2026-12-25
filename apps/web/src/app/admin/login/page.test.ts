import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { defaultLocale } from "@/i18n/config";
import { getT } from "@/i18n/server";
import { ENDED_PARAM } from "@/lib/session";

import LoginPage from "./page";

const markup = async (query: Record<string, string | string[]>) =>
  renderToStaticMarkup(await LoginPage({ searchParams: Promise.resolve(query) }));
const alertIn = (html: string) => /<p role="alert"[^>]*>([^<]*)<\/p>/.exec(html)?.[1];

describe("the sign-in after a change of password that found its session over (#887)", () => {
  it("says that the password was already changed, and which one to use", async () => {
    const t = await getT(defaultLocale);
    // The mark says it, whatever its value, and nothing from the address is ever shown.
    for (const value of ["1", "", "<b>x</b>", ["1", "2"]]) {
      const html = await markup({ [ENDED_PARAM]: value });
      expect(alertIn(html)?.replaceAll("&#x27;", "'")).toBe(t("admin.login.ended"));
      expect(html).not.toContain("x</b>");
    }
  });

  it("says nothing to anyone else", async () => {
    expect(alertIn(await markup({}))).toBeUndefined();
    expect(alertIn(await markup({ next: "/admin/queue" }))).toBeUndefined();
  });
});
