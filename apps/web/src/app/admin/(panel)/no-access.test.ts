import { readdirSync } from "node:fs";
import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";
import { FakeCookieJar, user } from "@/lib/test-helpers";

const { jar } = vi.hoisted(() => ({ jar: { current: null as unknown } }));
vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => new Headers(),
}));
vi.mock("next/navigation", async (original) => ({
  ...(await original<typeof import("next/navigation")>()),
  usePathname: () => "/admin",
  useRouter: () => ({ refresh: () => undefined, push: () => undefined }),
}));
vi.mock("next/font/local", () => ({ default: () => ({ variable: "font-probe" }) }));
// Stands in for the part that draws nothing, so that the page's HTML shows it is there (#1017).
vi.mock("../kept-pages", () => ({ DropKeptPages: () => "[kept pages dropped]" }));

import { decoded, signIn } from "./support/support-test-helpers";

const ID = "0f3a5c1e-1111-4222-8333-944455556666";
/** Each page that a permission opens, with its heading; and the routes that pass on its files. */
const PAGES: Record<string, (words: typeof en) => string> = {
  "followups/page.tsx": ({ admin }) => admin.followups.title,
  "pros/[proId]/page.tsx": ({ admin }) => admin.pros.title,
  "pros/page.tsx": ({ admin }) => admin.pros.title,
  "queue/page.tsx": ({ admin }) => admin.queue.title,
  "requests/[requestId]/page.tsx": ({ admin }) => admin.queue.title,
  "support/[ticketId]/page.tsx": ({ admin }) => admin.support.title,
  "support/page.tsx": ({ admin }) => admin.support.title,
};
const FILES = [
  "pros/[proId]/files/[fileId]/route.ts",
  "requests/[requestId]/media/[index]/route.ts",
];
/** Open to any of the staff (#724), or an admin's alone. */
const OTHERS = [
  "(home)/page.tsx",
  "agents/page.tsx",
  "disputes/[disputeId]/page.tsx",
  "disputes/[disputeId]/photos/[photoId]/route.ts",
  "disputes/page.tsx",
  "home/data/route.ts",
  "kpis/page.tsx",
];

const fetchMock = vi.fn<typeof fetch>();
/** The API: who asks, and one refusal of everything else. */
function refuses(status: number, code: string, locale: "en" | "es" = "en"): void {
  fetchMock.mockImplementation(async (input) =>
    String(input).endsWith("/v1/auth/me")
      ? Response.json(user("agent", { locale }))
      : Response.json({ error: { code, message: "the API's own words" } }, { status }),
  );
}
const params = Promise.resolve({ proId: ID, requestId: ID, ticketId: ID, fileId: ID, index: "0" });
async function load(name: string) {
  return (await import(/* @vite-ignore */ new URL(name, import.meta.url).href)) as {
    default: (props: unknown) => Promise<ReactElement>;
    GET: (request: Request, context: unknown) => Promise<Response>;
  };
}
async function open(name: string): Promise<string> {
  const page = await (await load(name)).default({ params, searchParams: Promise.resolve({}) });
  return decoded(renderToStaticMarkup(createElement("main", null, page)));
}

beforeEach(() => {
  const cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubGlobal("fetch", fetchMock);
  for (const [name, value] of Object.entries({
    API_INTERNAL_URL: "http://api.test.invalid:8000",
    API_TIMEOUT_MS: "1000",
    QUEUE_REFRESH_SECONDS: "30",
    OPS_FOLLOWUP_MAX_DAYS: "90",
  })) {
    vi.stubEnv(name, value);
  }
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

describe("a page that the reader's permissions do not open (#726)", () => {
  it("is one of these: a new page says here who may open it", () => {
    const files = readdirSync(new URL("./", import.meta.url), { recursive: true, encoding: "utf8" })
      .map((name) => name.replaceAll("\\", "/"))
      .filter((name) => /(^|\/)(page|route)\.tsx?$/.test(name));
    expect(files.sort()).toEqual([...Object.keys(PAGES), ...FILES, ...OTHERS].sort());
  });

  it.each(Object.entries(PAGES))(
    "%s says so, and what to do, in place of the page",
    async (name, title) => {
      for (const [locale, words] of [
        ["en", en],
        ["es", es as typeof en],
      ] as const) {
        refuses(403, "permission_required", locale);
        const html = await open(name);
        const said = /<div role="alert">(.*?)<\/a>/.exec(html)?.[1] ?? "";
        expect(html.match(/<h1[^>]*>([^<]*)<\/h1>/g)).toHaveLength(1);
        expect(html).toContain(`>${title(words)}</h1>`);
        expect(
          said
            .replace(/<[^>]+>/g, "|")
            .split("|")
            .filter(Boolean),
        ).toEqual([words.admin.noAccess.title, words.admin.noAccess.body, words.admin.error.home]);
        // One way on, the panel's home: no filter, no retry, no way to a list that is closed too.
        expect([...html.matchAll(/href="([^"]*)"/g)].map(([, href]) => href)).toEqual(["/admin"]);
        expect(html).not.toMatch(/<(button|input|select) /);
        // Nor is a page shown again that was read before it (#1017).
        expect(html.split("[kept pages dropped]")).toHaveLength(2);
      }
    },
  );

  it.each(Object.keys(PAGES))("%s: any other refusal is as before", async (name) => {
    for (const [status, code] of [
      [403, "forbidden"],
      [503, "permission_required"],
    ] as const) {
      refuses(status, code);
      const html = await open(name);
      expect(html).toContain('role="alert"');
      expect(html).not.toContain(en.admin.noAccess.title);
    }
  });

  it.each(Object.keys(PAGES))(
    "%s: a page that could not be read says nothing of the reader, but for a ticket that was refused (#1017)",
    async (name) => {
      for (const [status, code] of [
        [403, "forbidden"],
        [401, "invalid_token"],
        [503, "busy"],
      ] as const) {
        refuses(status, code);
        const refused = name === "support/[ticketId]/page.tsx" && status !== 503;
        expect((await open(name)).includes("[kept pages dropped]"), code).toBe(refused);
      }
    },
  );

  it.each(FILES)("%s answers 403 with nothing in it, never kept", async (name) => {
    const { GET } = await load(name);
    for (const [status, code, answered] of [
      [403, "permission_required", 403],
      [403, "forbidden", 502],
      [404, "not_found", 404],
    ] as const) {
      refuses(status, code);
      const response = await GET(new Request("http://panel.test.invalid/admin"), { params });
      expect([response.status, await response.text()]).toEqual([answered, ""]);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }
  });
});
