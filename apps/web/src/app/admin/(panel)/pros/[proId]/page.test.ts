import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeCookieJar, routeFetch } from "@/lib/test-helpers";

const { jar, controlTexts } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  // The text each decision control gets from the page, its error messages included.
  controlTexts: [] as { errors: Record<string, string> }[],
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
    // A missing record answers 404 (not-found.tsx, #494).
    notFound: () => {
      throw new Error("NEXT_NOT_FOUND");
    },
  };
});
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));
vi.mock("../decision-control", async (importOriginal) => {
  const real = await importOriginal<typeof import("../decision-control")>();
  const { createElement } = await import("react");
  return {
    ...real,
    DecisionControl: (props: Parameters<typeof real.DecisionControl>[0]) => {
      controlTexts.push(props.text);
      return createElement(real.DecisionControl, props);
    },
  };
});

import { ACCESS_TOKEN, decoded, me, requestsTo, signIn } from "../../support/support-test-helpers";
import {
  document,
  DOCUMENT_ID,
  FILE_URL,
  OLD_DOCUMENT_ID,
  pro,
  PRO_ID,
} from "../pros-test-helpers";
import type { Permission } from "../../permissions";
import ProPage from "./page";

const PRO = `/v1/admin/pros/${PRO_ID}`;
const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  controlTexts.length = 0;
  cookies = new FakeCookieJar();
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

function api(one: () => Response, locale = "en"): void {
  fetchMock.mockImplementation(
    routeFetch({ "/v1/auth/me": () => me("admin", locale), [PRO]: one }),
  );
}

async function markup(proId = PRO_ID): Promise<string> {
  return renderToStaticMarkup(await ProPage({ params: Promise.resolve({ proId }) }));
}

async function render(proId = PRO_ID): Promise<string> {
  return decoded(await markup(proId));
}

/** The labels of the page's buttons, in order. */
function buttons(page: string): string[] {
  return [...page.matchAll(/<button[^>]*>([^<]*)<\/button>/g)].map(([, label]) => label ?? "");
}

describe("pro page", () => {
  it("shows the profile, the documents with a preview link and the review buttons", async () => {
    api(() => Response.json(pro()));

    const html = await markup();
    const page = decoded(html);

    const [request] = requestsTo(fetchMock.mock.calls, PRO);
    expect(new Headers(request?.init?.headers).get("Authorization")).toBe(`Bearer ${ACCESS_TOKEN}`);
    expect(request?.init?.cache).toBe("no-store");
    for (const text of [
      "Lucía Ramírez",
      "Name on the account. Compare it with the ID document.",
      "Plumbing",
      "33301 Fort Lauderdale",
      "Not set up yet",
      "Photo ID",
      "Jan 31, 2031",
      "All pros",
    ]) {
      expect(page).toContain(text);
    }
    expect(page.replaceAll(/<[^>]+>/g, "")).toContain("Required: Photo ID, Insurance");
    expect(page).toContain("Not submitted yet: Insurance");
    // The pro's own text is shown as text, line breaks kept by the style: markup stays inert.
    expect(page).toContain("Plumber since 2009.\nCall me at 305-555-0141 <b>now</b>.");
    expect(html).toContain("&lt;b&gt;now&lt;/b&gt;");
    // The file opens in a new tab through the panel's own route, with no opener: the
    // storage's signed address is nowhere in the page (nor, so, in the browser's history).
    const [link] = page.match(/<a [^>]*href="\/admin\/pros\/[^"]*\/files\/[^>]*>/g) ?? [];
    expect(link).toContain(`href="/admin/pros/${PRO_ID}/files/${DOCUMENT_ID}"`);
    expect(link).toContain('target="_blank"');
    expect(link).toContain('rel="noopener noreferrer"');
    expect(html).not.toContain(FILE_URL);
    expect(html).not.toContain("storage.test.invalid");
    // A pending document can be approved or rejected; the pro too, each in two steps.
    expect(buttons(page)).toEqual(["Approve", "Reject", "Approve pro", "Reject pro"]);
    for (const button of page.match(/<button[^>]*>/g) ?? []) {
      expect(button).not.toContain('disabled=""');
    }
    // What an approval still needs, as the API lists it.
    expect(page).toContain("Before this pro can be approved");
    expect(page).toContain("Photo ID: no approved document");
    expect(page).toContain("Insurance: no approved document");
    expect(page).not.toContain("Earlier documents");
    expect(page).not.toContain(ACCESS_TOKEN);
  });

  it.each<[Permission[], string[], string[]]>([
    [
      ["approve_pros"],
      ["Approve pro", "Reject pro"],
      ["You can't review documents. An admin can give you this permission."],
    ],
    [
      ["review_documents"],
      ["Approve", "Reject"],
      ["You can't approve or reject pros. An admin can give you this permission."],
    ],
    [["approve_pros", "review_documents"], ["Approve", "Reject", "Approve pro", "Reject pro"], []],
  ])(
    "offers an agent with %j those decisions, and says why not the others (#726)",
    async (permissions, offered, told) => {
      fetchMock.mockImplementation(
        routeFetch({
          "/v1/auth/me": () => me("agent"),
          "/v1/admin/me": () => Response.json({ id: PRO_ID, role: "agent", permissions }),
          [PRO]: () => Response.json(pro()),
        }),
      );
      const page = await render();
      expect(buttons(page)).toEqual(offered);
      expect(page.match(/You can't [^<]*/g) ?? []).toEqual(told);
      // What there is to know of the documents and of the pro is there all the same.
      expect(page).toContain(`/files/${DOCUMENT_ID}"`);
      expect(page).toContain("Before this pro can be approved");
    },
  );

  it("keeps each decision's control without its buttons: a refusal just told stays on the page (#726)", async () => {
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": () => me("agent"),
        "/v1/admin/me": () => Response.json({ id: PRO_ID, role: "agent", permissions: [] }),
        [PRO]: () => Response.json(pro()),
      }),
    );
    // An answer that renews the session brings the page with it: a control that went would take
    // the reason along.
    const page = await render();
    expect(buttons(page)).toEqual([]);
    expect(page.match(/<p role="status"/g)).toHaveLength(2);
  });

  it("does not speak of a review when no document waits for one (#726)", async () => {
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": () => me("agent"),
        "/v1/admin/me": () =>
          Response.json({ id: PRO_ID, role: "agent", permissions: ["approve_pros"] }),
        [PRO]: () => Response.json(pro({ documents: [document({ status: "approved" })] })),
      }),
    );
    expect(await render()).not.toContain("You can't");
  });

  it("nor of a deleted account's documents, whatever their status: there is nothing to review (#726)", async () => {
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": () => me("agent"),
        "/v1/admin/me": () => Response.json({ id: PRO_ID, role: "agent", permissions: [] }),
        [PRO]: () => Response.json(pro({ pro_deleted: true })),
      }),
    );
    const page = await render();
    expect(page).toContain("There is nothing to review.");
    expect(page).not.toContain("You can't");
  });

  it("offers no review of a document that has a decision, and shows the earlier ones", async () => {
    api(() =>
      Response.json(
        pro({
          verification_status: "rejected",
          rejection_reason: "The ID <i>photo</i> is blurry.",
          reviewed_at: "2026-11-08T09:00:00Z",
          payouts_enabled: true,
          photo: { url: "https://storage.test.invalid/get/u/p.jpg?sig=p", expires_at: "x" },
          documents: [
            document({ status: "approved", reviewed_at: "2026-11-08T08:00:00Z", expires_on: null }),
            document({
              id: OLD_DOCUMENT_ID,
              doc_type: "insurance",
              status: "approved",
              expires_on: "2020-01-31",
            }),
          ],
          history: [
            document({
              id: "d0c0f3a5-3333-4444-8555-166677778841",
              status: "rejected",
              rejection_reason: "Cropped.",
            }),
          ],
          missing_types: [],
          approval_blockers: [
            { kind: "document_expired", doc_type: "insurance" },
            { kind: "no_category", doc_type: null },
            { kind: "no_service_area", doc_type: null },
          ],
        }),
      ),
    );

    const html = await markup();
    const page = decoded(html);

    // A rejected pro can be approved later; rejecting again is not offered.
    expect(buttons(page)).toEqual(["Approve pro"]);
    for (const text of [
      "Rejected",
      "The ID <i>photo</i> is blurry.",
      "Nov 8, 2026, 9:00 AM UTC",
      "Set up",
      "No expiry date",
      "Expired",
      "Earlier documents",
      "Cropped.",
      "Open the profile photo",
      "Insurance: the approved document has expired",
      "The pro has no category",
      "The pro has no service area",
    ]) {
      expect(page).toContain(text);
    }
    expect(html).toContain("&lt;i&gt;photo&lt;/i&gt;");
    expect(page).not.toContain("Not submitted yet");
    expect(page.match(/rel="noopener noreferrer"/g)).toHaveLength(4);
    expect(page).toContain(`href="/admin/pros/${PRO_ID}/files/photo"`);
    expect(html).not.toContain("sig=");
  });

  it("offers only a rejection of an approved pro, with nothing left to do", async () => {
    api(() =>
      Response.json(
        pro({
          legal_name: null,
          verification_status: "approved",
          documents: [],
          missing_types: [],
          approval_blockers: [],
        }),
      ),
    );

    const page = await render();

    expect(buttons(page)).toEqual(["Reject pro"]);
    // Without a name on the account the public name stands in, and the page says so.
    expect(page).toContain("Lucía R.");
    expect(page).toContain("The account has no full name to compare with the ID document.");
    expect(page).toContain("No documents yet");
    expect(page).not.toContain("Before this pro can be approved");
  });

  it.each(["not-a-uuid", "..", `${PRO_ID}x`])(
    "never asks the API for an id that is not a UUID (%s)",
    async (proId) => {
      api(() => Response.json(pro()));

      await expect(render(proId)).rejects.toThrow("NEXT_NOT_FOUND");
      expect(requestsTo(fetchMock.mock.calls, PRO)).toEqual([]);
    },
  );

  it("answers 404 when the pro does not exist (#494)", async () => {
    api(() => Response.json({ error: { code: "pro_not_found" } }, { status: 404 }));

    await expect(render()).rejects.toThrow("NEXT_NOT_FOUND");
  });

  it.each([
    ["the API refuses", () => Response.json({ error: { code: "x" } }, { status: 500 })],
    [
      "the API cannot be reached",
      () => {
        throw new TypeError("fetch failed");
      },
    ],
  ])("shows an error when %s", async (_, answer) => {
    api(answer);

    const page = await render();

    expect(page).toContain('role="alert"');
    expect(page).toContain("We couldn't load this pro. Try again in a moment.");
    expect(buttons(page)).toEqual([]);
  });

  it("says Deleted user for a deleted pro (#97)", async () => {
    api(() => Response.json(pro({ name: null, legal_name: null, pro_deleted: true })));
    const page = await render();
    expect(page).toMatch(/<h1[^>]*>Deleted user<\/h1>/);
    expect(page).not.toContain("No name on file");
  });

  it.each([
    [
      "en",
      "This account was deleted. There is nothing to review.",
      ["Decision", "Before this pro can be approved", "Review: Photo ID"],
    ],
    [
      "es",
      "Esta cuenta fue eliminada. No hay nada que revisar.",
      ["Decisión", "Antes de aprobar a este profesional", "Revisar: Identificación con foto"],
    ],
  ] as const)(
    "offers no decision and no document review for a deleted pro (%s, #607)",
    async (locale, deletedWords, hidden) => {
      // Still pending, with a pending document and blockers: the flag alone decides.
      api(() => Response.json(pro({ name: null, legal_name: null, pro_deleted: true })), locale);

      const page = await render();

      expect(buttons(page)).toEqual([]);
      expect(page).not.toContain('role="group"');
      for (const words of hidden) expect(page).not.toContain(words);
      expect(page).toContain(deletedWords);
      // The documents are still listed, with their link.
      expect(page).toContain(`href="/admin/pros/${PRO_ID}/files/${DOCUMENT_ID}"`);
    },
  );

  it("keeps the decision and the document review for a live pro (#607)", async () => {
    api(() => Response.json(pro({ pro_deleted: false })));

    const page = await render();

    expect(buttons(page)).toEqual(["Approve", "Reject", "Approve pro", "Reject pro"]);
    expect(page).toContain("Before this pro can be approved");
    expect(page).not.toContain("This account was deleted.");
  });

  it.each([
    ["en", "This account was deleted. There is nothing to review."],
    ["es", "Esta cuenta fue eliminada. No hay nada que revisar."],
  ] as const)(
    "words a refusal because the pro was deleted as such, not as already reviewed (%s, #607)",
    async (locale, deletedWords) => {
      api(() => Response.json(pro()), locale);

      await render();

      // The document's control and the pro's: both say the account was deleted.
      expect(controlTexts).toHaveLength(2);
      for (const text of controlTexts) {
        expect(text.errors.pro_deleted).toBe(deletedWords);
        expect(text.errors.pro_deleted).not.toBe(text.errors.already_reviewed);
      }
    },
  );

  it.each([
    ["en", "We couldn't confirm it. Try again: if it went through, you'll see it here."],
    ["es", "No pudimos confirmarlo. Vuelve a intentarlo: si ya se hizo, lo verás aquí."],
  ] as const)(
    "never says that a decision was not saved when nobody knows (%s, #953)",
    async (locale, unconfirmed) => {
      api(() => Response.json(pro()), locale);

      await render();

      // The document's control and the pro's.
      expect(controlTexts.map((text) => text.errors.unconfirmed)).toEqual([
        unconfirmed,
        unconfirmed,
      ]);
    },
  );

  it("is in Spanish for a Spanish-speaking staff member", async () => {
    api(() => Response.json(pro()), "es");

    const page = await render();

    for (const text of [
      "Todos los profesionales",
      "Plomería",
      "Identificación con foto",
      "Aprobar profesional",
      "Rechazar profesional",
      "Identificación con foto: sin documento aprobado",
      "31 ene 2031",
    ]) {
      expect(page).toContain(text);
    }
  });
});
