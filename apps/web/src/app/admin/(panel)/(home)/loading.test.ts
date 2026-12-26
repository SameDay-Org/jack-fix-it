import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeCookieJar, routeFetch } from "@/lib/test-helpers";

const { jar } = vi.hoisted(() => ({ jar: { current: null as unknown } }));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => new Headers(),
}));
vi.mock("next/navigation", async () => {
  const { RedirectSignal: Signal } = await import("@/lib/test-helpers");
  return {
    redirect: (url: string) => {
      throw new Signal(url);
    },
    useRouter: () => ({ refresh: () => undefined }),
  };
});

import { classesAt, layout } from "../loading-test-helpers";
import { decoded, me, signIn } from "../support/support-test-helpers";

import { CARDS, NUMBERS } from "./frame";
import { SHOWN_KEYS } from "./home";
import { answer, card, item } from "./home-test-helpers";
import HomeLoading from "./loading";
import PanelHome from "./page";

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  const cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

function api(locale = "en", role: "admin" | "agent" = "admin"): void {
  const cards = SHOWN_KEYS.map((key) =>
    card(key, { count: 3, items: [item(`${key}-1`), item(`${key}-2`), item(`${key}-3`)] }),
  );
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => me(role, locale),
      "/v1/admin/home": () => Response.json(answer(cards)),
    }),
  );
}

const loading = async () => decoded(renderToStaticMarkup(await HomeLoading()));
const page = async () => decoded(renderToStaticMarkup(await PanelHome()));
const box = (selector: string) => new RegExp(`<[a-z]+ [^>]*${selector}[^>]*>`);

describe("the home's loading view (#778)", () => {
  it("says it is loading, once, to a screen reader, and hides its placeholders", async () => {
    api();
    const html = await loading();

    expect(html).toMatch(/<div aria-busy="true"/);
    expect(html).toMatch(/<p role="status" class="sr-only">Loading the board…<\/p>/);
    expect(html).not.toContain("<a ");
  });

  it("greets as the page does: the h1 is not a placeholder", async () => {
    api();
    const [shown, waiting] = [await page(), await loading()];
    const h1 = /<h1[^>]*>[^<]*<\/h1>/;

    expect(h1.exec(waiting)?.[0]).toBe(h1.exec(shown)?.[0]);
  });

  it("lays out the numbers, the grid and every card in the page's own boxes", async () => {
    api();
    const [shown, waiting] = [await page(), await loading()];

    for (const key of SHOWN_KEYS) {
      expect(layout(classesAt(waiting, box(`data-card="${key}"`)))).toEqual(
        layout(classesAt(shown, box(`data-card="${key}"`))),
      );
    }
    for (const frame of [NUMBERS, CARDS]) {
      expect(waiting).toContain(`class="${frame}"`);
      expect(shown).toContain(`class="${frame}"`);
    }
    // The cards' box is out of scroll anchoring: a reorder must not scroll the page (#778).
    expect(CARDS.split(" ")).toContain("[overflow-anchor:none]");
    // Each of the reader's numbers: a line on a phone, a box in a row of three from 640 px.
    const stat = layout(classesAt(shown, /<div class="[^"]*\bp-3\b[^"]*">/));
    expect(layout(classesAt(waiting, box('data-skeleton="stat"')))).toEqual(stat);
    expect(stat).toEqual(expect.arrayContaining(["items-center", "sm:flex-col", "sm:p-4"]));
  });

  it("has no place for a card that only admins get (#945)", async () => {
    api("en", "agent");
    const keys = [...(await loading()).matchAll(/data-card="([^"]*)"/g)].map(([, key]) => key);
    expect(keys).toEqual(SHOWN_KEYS.filter((key) => key !== "requests_unattended"));
  });

  it("holds the words it knows unseen, so their places wrap as the page's will, in Spanish too", async () => {
    api("es");
    const html = await loading();

    for (const words of [
      "Solicitudes que tienes",
      "Tus seguimientos pendientes",
      "Cerradas hoy",
      "Solicitudes nuevas",
      "Ver todo",
    ]) {
      expect(html).toMatch(new RegExp(`<span class="invisible">${words}</span>`));
    }
  });
});
