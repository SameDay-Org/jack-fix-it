import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeCookieJar, RedirectSignal, routeFetch, user } from "@/lib/test-helpers";

const { jar, revalidatePath } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  revalidatePath: vi.fn<(path: string, type?: string) => void>(),
}));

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
vi.mock("next/cache", () => ({ revalidatePath }));

import { ACCESS_TOKEN, me, requestsTo, signIn } from "../(panel)/support/support-test-helpers";
import { setLanguage } from "./actions";

const ME = "/v1/auth/me";
const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  const cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubEnv("REFRESH_TOKEN_TTL_SECONDS", "2592000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
  revalidatePath.mockReset();
});

/** GET /me says who is signed in; PATCH /me is the change, answered by `patch`. */
function api(patch: () => Response, role: "agent" | "admin" | "customer" = "agent"): void {
  fetchMock.mockImplementation((input, init) =>
    init?.method === "PATCH"
      ? Promise.resolve(patch())
      : routeFetch({
          [ME]: () => me(role),
          "/v1/auth/logout": () => new Response(null, { status: 204 }),
        })(input, init),
  );
}

function submit(locale: string | null) {
  const form = new FormData();
  if (locale !== null) form.set("locale", locale);
  return setLanguage({ failed: false }, form);
}

const patches = () =>
  requestsTo(fetchMock.mock.calls, ME).filter(({ init }) => init?.method === "PATCH");

describe("setLanguage", () => {
  it.each(["es", "en"])("keeps %s on the staff member's own account", async (locale) => {
    api(() => Response.json(user("agent", { locale })));
    expect(await submit(locale)).toEqual({ failed: false });

    const [patch] = patches();
    expect(patches()).toHaveLength(1);
    expect(JSON.parse(String(patch.init?.body))).toEqual({ locale });
    expect(new Headers(patch.init?.headers).get("Authorization")).toBe(`Bearer ${ACCESS_TOKEN}`);
    // Every panel page is written in that language.
    expect(revalidatePath).toHaveBeenCalledExactlyOnceWith("/admin", "layout");
  });

  it.each([null, "", "pt", "en-US", "ES"])(
    "sends nothing for %j: not a language the panel has",
    async (locale) => {
      api(() => Response.json(user("agent")));
      expect(await submit(locale)).toEqual({ failed: true });
      expect(fetchMock).not.toHaveBeenCalled();
      expect(revalidatePath).not.toHaveBeenCalled();
    },
  );

  it.each([422, 429, 500])(
    "says the language did not change when the API answers %d",
    async (status) => {
      api(() => Response.json({ detail: "no" }, { status }));
      expect(await submit("es")).toEqual({ failed: true });
      expect(revalidatePath).not.toHaveBeenCalled();
    },
  );

  it("says the language did not change when the API does not answer", async () => {
    api(() => {
      throw new TypeError("fetch failed");
    });
    expect(await submit("es")).toEqual({ failed: true });
  });

  it("changes nothing for someone who is not staff: the session ends at the login", async () => {
    api(() => Response.json(user("customer")), "customer");
    await expect(submit("es")).rejects.toBeInstanceOf(RedirectSignal);
    expect(patches()).toHaveLength(0);
  });
});
