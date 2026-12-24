import { readdirSync } from "node:fs";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeCookieJar, RedirectSignal, routeFetch, user } from "@/lib/test-helpers";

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
    // As Next's own: an error the framework threw to leave (here, the redirect) goes on its way.
    unstable_rethrow: (error: unknown) => {
      if (error instanceof Signal) throw error;
    },
    notFound: () => {
      throw new Error("not found");
    },
  };
});
// Next's font loader is a build-time transform; here it only has to give a class name.
vi.mock("next/font/local", () => ({ default: () => ({ variable: "font-probe" }) }));

import { signIn } from "./support/support-test-helpers";

/** Every page and route handler of the panel, by its file: a new one is here by itself. */
const files = readdirSync(new URL("./", import.meta.url), { recursive: true, encoding: "utf8" })
  .map((name) => name.replaceAll("\\", "/"))
  .filter((name) => /(^|\/)(layout|page|route)\.tsx?$/.test(name))
  .sort();

const ID = "0f3a5c1e-1111-4222-8333-944455556666";
/** A value for each `[segment]` of a file's path: an id, or the first of a list. */
const paramsOf = (name: string) =>
  Object.fromEntries(
    [...name.matchAll(/\[(\w+)\]/g)].map(([, key]) => [key, key === "index" ? "0" : ID]),
  );

type Handler = (request: Request, context: unknown) => Promise<unknown>;
type PanelFile = {
  default?: (props: unknown) => Promise<unknown>;
  generateMetadata?: (props: unknown) => Promise<unknown>;
  GET?: Handler;
};

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  const cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
  // An admin, whom no role check stops: what stops them is the temporary password. Any other
  // call than /me fails the test.
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => Response.json(user("admin", { password_change_required: true })),
    }),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

describe("the panel is closed to a temporary password (#857)", () => {
  it("knows the panel's files", () => {
    expect(files).toEqual(
      expect.arrayContaining(["(home)/page.tsx", "home/data/route.ts", "layout.tsx"]),
    );
    expect(files.length).toBeGreaterThan(12);
  });

  it.each(files)("%s sends it to the change page and reads nothing", async (name) => {
    const file = (await import(
      /* @vite-ignore */ new URL(name, import.meta.url).href
    )) as PanelFile;
    const params = Promise.resolve(paramsOf(name));
    const props = { params, searchParams: Promise.resolve({}), children: null };
    const runs = [
      file.default && (() => file.default!(props)),
      file.generateMetadata && (() => file.generateMetadata!(props)),
      file.GET && (() => file.GET!(new Request("http://panel.test.invalid/admin"), { params })),
    ].filter((run) => run !== undefined);

    expect(runs.length).toBeGreaterThan(0);
    for (const run of runs) {
      const left = await run().catch((signal: unknown) => signal);
      expect(left).toBeInstanceOf(RedirectSignal);
      expect(left).toMatchObject({ url: "/admin/change-password" });
    }
    const asked = fetchMock.mock.calls.map(([input]) => new URL(String(input)).pathname);
    expect(new Set(asked)).toEqual(new Set(["/v1/auth/me"]));
  });
});
