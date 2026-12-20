import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";
import { FakeCookieJar, RedirectSignal, routeFetch } from "@/lib/test-helpers";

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
  };
});
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

import { classesAt, layout } from "../loading-test-helpers";
import { decoded, me, requestsTo, signIn } from "../support/support-test-helpers";
import { hoursAgo, NOW, summary } from "./disputes-test-helpers";
import DisputesLoading from "./loading";
import DisputesPage from "./page";

const LIST = "/v1/admin/disputes";
const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

function api(list: () => Response, { role = "agent", locale = "en" } = {}): void {
  fetchMock.mockImplementation(
    routeFetch({ "/v1/auth/me": () => me(role as "agent" | "admin", locale), [LIST]: list }),
  );
}

async function render(query: Record<string, string> = {}): Promise<string> {
  return decoded(
    renderToStaticMarkup(await DisputesPage({ searchParams: Promise.resolve(query) })),
  );
}

function listCalls(): URL[] {
  return requestsTo(fetchMock.mock.calls, LIST).map(({ url }) => url);
}

const THREE = [
  summary({
    id: "11111111-1111-4111-8111-111111111111",
    public_code: "JFX-OLD1",
    opened_at: hoursAgo(50),
  }),
  summary({
    id: "22222222-2222-4222-8222-222222222222",
    public_code: "JFX-MID2",
    opened_at: hoursAgo(30),
  }),
  summary({
    id: "33333333-3333-4333-8333-333333333333",
    public_code: "JFX-NEW3",
    opened_at: hoursAgo(3),
  }),
];

describe("disputes page", () => {
  it("asks for the open disputes by default, and the resolved ones when chosen", async () => {
    api(() => Response.json({ disputes: [] }));
    await render();
    await render({ status: "resolved" });
    await render({ status: "everything" });
    expect(listCalls().map((url) => url.searchParams.get("status"))).toEqual([
      "open",
      "resolved",
      "open",
    ]);
  });

  it("keeps the API's order, the longest waiting on top, in the table and in the cards", async () => {
    api(() => Response.json({ disputes: THREE }));
    const page = await render();
    const table = page.slice(page.indexOf("<table"), page.indexOf("</table>"));
    const cards = page.slice(page.indexOf("</table>"));
    for (const part of [table, cards]) {
      const codes = [...part.matchAll(/>(JFX-[A-Z0-9]+)</g)].map(([, code]) => code);
      expect(codes).toEqual(["JFX-OLD1", "JFX-MID2", "JFX-NEW3"]);
    }
  });

  it("colors the wait: quiet, amber after 24 h, red after 48 h, said in words too", async () => {
    api(() => Response.json({ disputes: THREE }));
    const page = await render();
    const table = page.slice(page.indexOf("<table"), page.indexOf("</table>"));
    const timers = [...table.matchAll(/data-tone="(\w+)"[^>]*>([^<]+)</g)].map(([, tone, text]) => [
      tone,
      text,
    ]);
    expect(timers).toEqual([
      ["late", "Opened 2 d ago · overdue"],
      ["warn", "Opened 30 h ago · waiting long"],
      ["calm", "Opened 3 h ago"],
    ]);
    expect(table).toMatch(/data-tone="late"[^>]*class="[^"]*bg-danger/);
    expect(table).toMatch(/data-tone="warn"[^>]*class="[^"]*bg-warning/);
  });

  it("takes its amber and red limits from the settings", async () => {
    vi.stubEnv("DISPUTE_AGE_WARN_HOURS", "2");
    vi.stubEnv("DISPUTE_AGE_LATE_HOURS", "4");
    api(() => Response.json({ disputes: [THREE[2]] }));
    expect(await render()).toContain('data-tone="warn"');
  });

  it("is a table with headers on a wide screen and cards on a phone", async () => {
    api(() => Response.json({ disputes: THREE }));
    const page = await render();
    expect(page).toMatch(/<div class="hidden [^"]*lg:block"><table/);
    expect(page.match(/<th scope="col"/g)).toHaveLength(6);
    expect(page.match(/<th scope="row"/g)).toHaveLength(3);
    expect(page).toMatch(/<ul class="[^"]*lg:hidden"/);
    expect(
      page.match(/href="\/admin\/disputes\/11111111-1111-4111-8111-111111111111"/g),
    ).toHaveLength(2);
  });

  it("shows the reason, the first names and the money from cents", async () => {
    api(() => Response.json({ disputes: [summary({ reason_code: "no_show" })] }));
    const page = await render();
    expect(page).toContain("Pro didn't show up");
    expect(page).toContain('Jamie<span class="text-gray-500"> · </span>Dan');
    expect(page).toContain("$132.50 / $100.00");
  });

  it("says when the customer's total is not on record, and when a name is missing", async () => {
    api(() =>
      Response.json({
        disputes: [summary({ customer_total_cents: null, currency: null, pro_first_name: null })],
      }),
    );
    const page = await render();
    expect(page).toContain("Not on record / $100.00");
    expect(page).toContain("No name");
  });

  it("says Deleted user for a deleted customer or pro (#97)", async () => {
    api(() =>
      Response.json({ disputes: [summary({ customer_first_name: null, customer_deleted: true })] }),
    );
    const page = await render();
    expect(page).toContain("Deleted user");
    expect(page).toContain("Dan");
    expect(page).not.toContain("No name");

    api(() => Response.json({ disputes: [summary({ pro_first_name: null, pro_deleted: true })] }));
    const other = await render();
    expect(other).toContain("Deleted user");
    expect(other).toContain("Jamie");
  });

  it("shows how a resolved dispute was settled, and when", async () => {
    api(() =>
      Response.json({
        disputes: [
          summary({
            status: "resolved",
            resolution: "partial_release",
            resolved_at: hoursAgo(1),
            pro_release_cents: 4_550,
            customer_refund_cents: 7_220,
          }),
        ],
      }),
    );
    const page = await render({ status: "resolved" });
    expect(page).toContain(">Split<");
    expect(page).not.toContain("data-tone=");
    expect(page).toContain("Nov 18, 2026");
  });

  it("marks a dispute whose refund Stripe failed, in the table and in its card", async () => {
    api(() =>
      Response.json({
        disputes: [THREE[0], summary({ ...THREE[1], refund_failed: true }), THREE[2]],
      }),
    );
    const page = await render();
    const chips = [...page.matchAll(/<span class="([^"]*)" data-refund="failed">([^<]*)</g)];
    expect(chips.map(([, , text]) => text)).toEqual(["Refund failed", "Refund failed"]);
    expect(chips[0]?.[1]).toContain("bg-danger");
    const table = page.slice(page.indexOf("<table"), page.indexOf("</table>"));
    const row = table.slice(table.indexOf("JFX-MID2"), table.indexOf("JFX-NEW3"));
    expect(row).toContain("Refund failed");
  });

  it("marks the chosen view", async () => {
    api(() => Response.json({ disputes: [] }));
    const page = await render({ status: "resolved" });
    const links = [...page.matchAll(/<a [^>]*>/g)].map(([tag]) => tag);
    const current = links.filter((tag) => tag.includes('aria-current="true"'));
    expect(current).toHaveLength(1);
    expect(current[0]).toContain('href="/admin/disputes?status=resolved"');
  });

  it.each([
    [{}, "No open disputes."],
    [{ status: "resolved" }, "No resolved disputes yet."],
  ])("says when there is nothing in %o", async (query, text) => {
    api(() => Response.json({ disputes: [] }));
    const page = await render(query);
    expect(page).toContain(text);
    expect(page).not.toContain("<table");
  });

  it.each([500, 429])("shows an error with a retry of the same view on %s", async (status) => {
    api(() => Response.json({ error: { code: "x", message: "raw API text" } }, { status }));
    const page = await render({ status: "resolved" });
    expect(page).toMatch(/<div [^>]*role="alert"/);
    expect(page).toContain("We couldn't load the disputes.");
    expect(page).toMatch(/href="\/admin\/disputes\?status=resolved"[^>]*>Try again</);
    expect(page).not.toContain("raw API text");
  });

  it("shows an error when the API does not answer", async () => {
    api(() => {
      throw new TypeError("fetch failed");
    });
    expect(await render()).toContain("We couldn't load the disputes.");
  });

  it("speaks Spanish", async () => {
    api(() => Response.json({ disputes: THREE }), { locale: "es" });
    const page = await render();
    expect(page).toContain("Disputas");
    expect(page).toContain("Abierta hace 2 d · atrasada");
    expect(page).toContain("Trabajo sin terminar");
  });

  it("asks nothing of the disputes without a staff session", async () => {
    cookies.reset({});
    api(() => Response.json({ disputes: THREE }));
    await expect(render()).rejects.toBeInstanceOf(RedirectSignal);
    expect(listCalls()).toHaveLength(0);
  });
});

describe("disputes loading state", () => {
  it.each([
    ["en", en],
    ["es", es],
  ] as const)(
    "holds the page's frame in the page's words, and says so (%s)",
    async (locale, text) => {
      api(() => Response.json({ disputes: [] }), { locale });

      const page = decoded(renderToStaticMarkup(await DisputesLoading()));

      expect(page).toContain('aria-busy="true"');
      // The same heading and sentence as the page, so they do not move when the list arrives.
      expect(page).toMatch(new RegExp(`<h1[^>]*>${text.admin.disputes.title}</h1>`));
      expect(page).toContain(`>${text.admin.disputes.subtitle}</p>`);
      expect(page).toContain(`<p role="status" class="sr-only">${text.admin.disputes.loading}</p>`);
      // Each filter's place holds its own words, unseen: it is as wide as the tab.
      const filters = [
        ...page.matchAll(/data-skeleton="control"[^>]*><span class="invisible">([^<]*)</g),
      ];
      const { open, resolved } = text.admin.disputes.filter;
      expect(filters.map((match) => match[1])).toEqual([open, resolved]);
      // The table's head holds the page's column names, unseen: it wraps where the page's will.
      const columns = [...page.matchAll(/<th scope="col"[^>]*><span class="invisible">([^<]*)</g)];
      expect(columns.map((match) => match[1])).toEqual(Object.values(text.admin.disputes.columns));
      expect(page.match(/data-skeleton="table-row"/g)).toHaveLength(6);
      expect(page.match(/data-skeleton="row"/g)).toHaveLength(6);
      expect(page).not.toMatch(/<(a|button) /);
      expect(listCalls()).toHaveLength(0);
      // Only the sheen moves, and the panel's one Reduce Motion rule stops it (theme/panel.css).
      expect(page).not.toMatch(/animate-(pulse|spin|bounce)/);
    },
  );

  it("is laid out as the page is: one table from 1024 px, a card per dispute under it", async () => {
    api(() => Response.json({ disputes: THREE }));
    const loading = decoded(renderToStaticMarkup(await DisputesLoading()));
    const page = await render();

    expect(classesAt(loading, /^<div[^>]*>/)).toEqual(classesAt(page, /^<div[^>]*>/));
    expect(classesAt(loading, /<div aria-hidden="true" data-part="control"[^>]*>/)).toEqual(
      classesAt(page, /<nav[^>]*>/),
    );
    const table = layout(classesAt(page, /<div[^>]*>(?=<table)/));
    expect(table).toEqual(expect.arrayContaining(["hidden", "lg:block"]));
    expect(
      layout(classesAt(loading, /<div aria-hidden="true" data-skeleton="table"[^>]*>/)),
    ).toEqual(table);
    expect(classesAt(loading, /<th scope="col"[^>]*>/)).toEqual(
      classesAt(page, /<th scope="col"[^>]*>/),
    );
    const cards = classesAt(page, /<ul[^>]*lg:hidden[^>]*>/);
    expect(cards).toContain("lg:hidden");
    expect(classesAt(loading, /<ul[^>]*lg:hidden[^>]*>/)).toEqual(cards);
    expect(layout(classesAt(loading, /<div data-skeleton="row"[^>]*>/))).toEqual(
      layout(classesAt(page, /(?<=<ul[^>]*lg:hidden[^>]*><li>)<div[^>]*>/)),
    );
  });
});
