import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";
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
    useRouter: () => ({ refresh: () => {} }),
  };
});
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

import { classesAt, layout } from "../../loading-test-helpers";
import { decoded, me, requestsTo, signIn } from "../../support/support-test-helpers";
import {
  CODE,
  dispute,
  DISPUTE_ID,
  hoursAgo,
  NOW,
  payment,
  PHOTO_ID,
  refund,
  REPLY,
  SIGNED_URL,
  transfer,
} from "../disputes-test-helpers";
import DisputeLoading from "./loading";
import DisputePage from "./page";

const DETAIL = `/v1/admin/disputes/${DISPUTE_ID}`;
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

function api(
  detail: () => Response,
  { role = "admin", locale = "en" }: { role?: "agent" | "admin"; locale?: string } = {},
): void {
  fetchMock.mockImplementation(
    routeFetch({ "/v1/auth/me": () => me(role, locale), [DETAIL]: detail }),
  );
}

async function markup(disputeId = DISPUTE_ID): Promise<string> {
  return renderToStaticMarkup(await DisputePage({ params: Promise.resolve({ disputeId }) }));
}

async function render(disputeId = DISPUTE_ID): Promise<string> {
  return decoded(await markup(disputeId));
}

describe("dispute page", () => {
  it("shows both sides' text as plain text, never as markup", async () => {
    api(() => Response.json(dispute()));
    const raw = await markup();
    // React escaped the sentinel: no tag reached the page.
    expect(raw).not.toContain("<script>alert");
    expect(raw).not.toContain("<b>bold</b>");
    expect(raw).toContain(
      "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &lt;b&gt;bold&lt;/b&gt;",
    );
    const page = decoded(raw);
    expect(page).toContain("The customer's report");
    expect(page).toContain("The pro's reply");
    expect(page).toContain(REPLY);
    // Read at a readable width once the page is wide (max-w-prose from 1280 px).
    expect(page).toMatch(/whitespace-pre-wrap xl:max-w-prose">The tap still leaks.\n</);
  });

  it("says Deleted user for a deleted customer or pro (#97)", async () => {
    api(() => Response.json(dispute({ customer_first_name: null, customer_deleted: true })));
    const page = await render();
    expect(page).toContain("Deleted user");
    expect(page).toContain("Dan");
    expect(page).not.toContain("No name");

    api(() => Response.json(dispute({ pro_first_name: null, pro_deleted: true })));
    const other = await render();
    expect(other).toContain("Deleted user");
    expect(other).toContain("Jamie");
  });

  it("says when the pro has not replied", async () => {
    api(() => Response.json(dispute({ pro_reply: null, pro_replied_at: null })));
    expect(await render()).toContain("The pro hasn't replied.");
  });

  it("shows the photos only through the panel's route, never the signed address", async () => {
    api(() => Response.json(dispute()));
    const raw = await markup();
    const route = `/admin/disputes/${DISPUTE_ID}/photos/${PHOTO_ID}`;
    expect(raw).toContain(`<img src="${route}" alt="Photo 1 of the report" loading="lazy"`);
    expect(raw).toContain(`href="${route}"`);
    expect(raw).not.toContain(SIGNED_URL);
    expect(raw).not.toContain("storage.test.invalid");
    expect(raw).not.toContain("X-Amz-Signature");
  });

  it("says how many photos are still being checked, and when there are none", async () => {
    api(() => Response.json(dispute({ photos: [], photos_pending: 2 })));
    expect(await render()).toContain("Photos still being checked: 2.");
    api(() => Response.json(dispute({ photos: [], photos_pending: 0 })));
    expect(await render()).toContain("No photos with this report.");
  });

  it("shows the money as the API froze it", async () => {
    api(() => Response.json(dispute()));
    const page = await render();
    for (const [term, value] of [
      ["Customer paid", "$132.50"],
      ["Of which tax", "$7.50"],
      ["Pro payout", "$100.00"],
      ["Platform fee", "$25.00"],
      ["Payment", "Paid"],
      ["Refund", "None"],
      ["Payout to the pro", "None"],
    ]) {
      expect(page).toMatch(
        new RegExp(`<dt[^>]*>${term}</dt><dd[^>]*>(<span[^>]*>)?${value.replace("$", "\\$")}`),
      );
    }
  });

  it("says when the job's payment is missing", async () => {
    api(() =>
      Response.json(dispute({ payment: null, customer_total_cents: null, currency: null })),
    );
    expect(await render()).toContain(
      "No payment on record for this job: it needs a review before it can be resolved.",
    );
  });

  it("puts a banner over a refund Stripe has not finished", async () => {
    api(() =>
      Response.json(
        dispute({
          refund: refund({ status: "created", stripe_status: "pending", amount_cents: 7_220 }),
        }),
      ),
    );
    const page = await render();
    expect(page).toMatch(
      /<section aria-labelledby="refund-banner" data-refund="pending" class="[^"]*bg-warning/,
    );
    expect(page).toContain("A refund is being processed");
    expect(page).toContain("Stripe hasn't finished the refund of $72.20 yet.");
    expect(page).toContain("$72.20</span> · Processing at Stripe");
  });

  it("puts the same banner over an attempt still under way, before Stripe holds a refund", async () => {
    api(() =>
      Response.json(
        dispute({
          refund: refund({ status: "pending", stripe_status: null, stripe_refund_id: null }),
        }),
      ),
    );
    const page = await render();
    expect(page).toContain('data-refund="pending"');
    expect(page).toContain("$132.50</span> · Being processed");
  });

  it("puts a red banner over a refund Stripe failed: the money did not go back", async () => {
    api(() =>
      Response.json(
        dispute({
          refund_failed: true,
          refund: refund({ status: "created", stripe_status: "failed" }),
        }),
      ),
    );
    const page = await render();
    expect(page).toMatch(/data-refund="failed" class="[^"]*bg-danger/);
    expect(page).toContain("The refund failed");
    expect(page).toContain("the money did not go back to the customer");
    expect(page).toContain("Ask an engineer to repair it in Stripe.");
    expect(page).toContain("· Failed at Stripe");
  });

  it("says when the last refund attempt did not go through, with Stripe's code", async () => {
    api(() =>
      Response.json(
        dispute({
          refund: refund({
            status: "failed",
            stripe_status: null,
            stripe_refund_id: null,
            last_error_code: "charge_disputed",
          }),
        }),
      ),
    );
    const page = await render();
    expect(page).toMatch(/data-refund="attempt_failed" class="[^"]*bg-warning/);
    expect(page).toContain("The last refund attempt didn't go through");
    expect(page).toContain("send the same decision again, or ask an engineer to check Stripe");
    expect(page).toContain("Stripe code: charge_disputed");
  });

  it("puts no banner over a refund Stripe made", async () => {
    api(() => Response.json(dispute({ refund: refund({ status: "created" }) })));
    const page = await render();
    expect(page).not.toContain("refund-banner");
    expect(page).toContain("$132.50</span> · Refunded");
  });

  it("puts a red banner in the money block when a payout may need to be reversed", async () => {
    api(() => Response.json(dispute({ transfer: transfer({ needs_reversal_at: hoursAgo(1) }) })));
    const page = await render();
    const money = page.slice(page.indexOf(">Money<"), page.indexOf(">Job history<"));
    expect(money).toMatch(
      /<p role="alert" data-reversal="true" class="[^"]*bg-danger[^"]*">.*A payout may need to be reversed: ask an engineer\.<\/p>/,
    );
  });

  it("puts no reversal banner when the payout is fine, or when there is none", async () => {
    for (const payout of [transfer(), null]) {
      api(() => Response.json(dispute({ transfer: payout })));
      const page = await render();
      expect(page).not.toContain("data-reversal");
      expect(page).not.toContain('role="alert"');
    }
  });

  it("says it in Spanish", async () => {
    api(() => Response.json(dispute({ transfer: transfer({ needs_reversal_at: hoursAgo(1) }) })), {
      locale: "es",
    });
    expect(await render()).toMatch(
      /<p role="alert" data-reversal="true" class="[^"]*bg-danger[^"]*">.*Puede que haya que revertir un pago al profesional: pide ayuda a un ingeniero\.<\/p>/,
    );
  });

  it("lists the job's history", async () => {
    api(() => Response.json(dispute()));
    const page = await render();
    const history = page.slice(page.indexOf("Job history"));
    expect(history.indexOf(">Completed<")).toBeLessThan(history.indexOf(">Disputed<"));
  });

  it("gives an admin the resolve control", async () => {
    api(() => Response.json(dispute()), { role: "admin" });
    const page = await render();
    expect(page).toContain("Review the decision");
    expect(page).toContain("Release the payout to the pro");
    expect(page).toContain("Refund the customer in full");
    expect(page).not.toContain("Only admins can resolve disputes.");
  });

  it("shows an agent the dispute read-only: no decision, no note, no button", async () => {
    api(() => Response.json(dispute()), { role: "agent" });
    const page = await render();
    expect(page).toContain("Only admins can resolve disputes.");
    expect(page).not.toContain("Review the decision");
    expect(page).not.toContain('type="radio"');
    expect(page).not.toContain("<textarea");
    expect(page).not.toContain("<form");
  });

  it("shows a resolved dispute's resolution: decision, when, who, amounts and note", async () => {
    api(() =>
      Response.json(
        dispute({
          status: "resolved",
          resolution: "partial_release",
          resolved_at: hoursAgo(1),
          resolved_by: user("admin").id,
          pro_release_cents: 4_550,
          customer_refund_cents: 7_220,
          resolution_note: "Half the job was done.\n<i>checked photos</i>",
          refund: refund({ amount_cents: 7_220 }),
          job_status: "disputed",
        }),
      ),
    );
    const page = await render();
    const resolution = page.slice(page.indexOf(">Resolution<"));
    expect(resolution).toMatch(/<dt[^>]*>Decision<\/dt><dd[^>]*>Split</);
    expect(resolution).toMatch(/<dt[^>]*>By<\/dt><dd[^>]*>You</);
    expect(resolution).toMatch(/<dt[^>]*>Released to the pro<\/dt><dd[^>]*>\$45.50</);
    expect(resolution).toMatch(/<dt[^>]*>Refunded to the customer<\/dt><dd[^>]*>\$72.20</);
    expect(resolution).toContain("Half the job was done.\n<i>checked photos</i>");
    expect(resolution).toMatch(/<p class="[^"]*\bxl:max-w-prose\b[^"]*">Half the job was done/);
    expect(await markup()).toContain("&lt;i&gt;checked photos&lt;/i&gt;");
    expect(page).not.toContain("Review the decision");
  });

  it("names another admin by the id the API gives", async () => {
    const other = "8d2c4e6a-1111-4222-8333-944455556666";
    api(() =>
      Response.json(dispute({ status: "resolved", resolution: "released", resolved_by: other })),
    );
    expect(await render()).toContain(other);
  });

  it("shows the code, the reason and the wait", async () => {
    api(() => Response.json(dispute({ opened_at: hoursAgo(30) })));
    const page = await render();
    expect(page).toContain(`<h1 class="text-2xl font-bold">Dispute ${CODE}</h1>`);
    expect(page).toContain("Work not finished");
    expect(page).toMatch(/data-tone="warn"[^>]*>Opened 30 h ago · waiting long</);
  });

  it("does not ask the API for an id that is not a UUID", async () => {
    api(() => Response.json(dispute()));
    const page = await render("not-a-uuid");
    expect(page).toContain("We couldn't find this dispute.");
    expect(requestsTo(fetchMock.mock.calls, DETAIL)).toHaveLength(0);
  });

  it("says when the dispute does not exist", async () => {
    api(() => Response.json({ error: { code: "not_found" } }, { status: 404 }));
    expect(await render()).toContain("We couldn't find this dispute.");
  });

  it("shows an error with a retry when the API fails", async () => {
    api(() => Response.json({ error: { code: "x", message: "raw API text" } }, { status: 500 }));
    const page = await render();
    expect(page).toMatch(/<div [^>]*role="alert"/);
    expect(page).toContain("We couldn't load this dispute.");
    expect(page).toContain(`href="/admin/disputes/${DISPUTE_ID}"`);
    expect(page).not.toContain("raw API text");
  });

  it("speaks Spanish", async () => {
    api(() => Response.json(dispute({ refund: refund({ stripe_status: "pending" }) })), {
      locale: "es",
    });
    const page = await render();
    expect(page).toContain(`Disputa ${CODE}`);
    expect(page).toContain("El reporte del cliente");
    expect(page).toContain("Un reembolso está en proceso");
    expect(page).toContain("Revisar la decisión");
  });

  it("asks nothing of the dispute without a staff session", async () => {
    cookies.reset({});
    api(() => Response.json(dispute()));
    await expect(render()).rejects.toBeInstanceOf(RedirectSignal);
    expect(requestsTo(fetchMock.mock.calls, DETAIL)).toHaveLength(0);
  });

  it("uses the payment's own numbers, never sums of its own", async () => {
    // Amounts that do not add up: the page shows each as given.
    api(() =>
      Response.json(
        dispute({ payment: payment({ customer_total_cents: 99_999, pro_payout_cents: 1 }) }),
      ),
    );
    const page = await render();
    expect(page).toContain("$999.99");
    expect(page).toMatch(/<dt[^>]*>Pro payout<\/dt><dd[^>]*>\$0.01</);
  });
});

describe("dispute loading state", () => {
  it.each([
    ["en", en],
    ["es", es],
  ] as const)(
    "holds the record's frame in the page's words, and says so (%s)",
    async (locale, text) => {
      api(() => Response.json(dispute()), { locale });

      const page = decoded(renderToStaticMarkup(await DisputeLoading()));

      expect(page).toContain('aria-busy="true"');
      expect(page).toContain(
        `<p role="status" class="sr-only">${text.admin.disputes.detail.loading}</p>`,
      );
      // The way back is the real link: it works while the record loads.
      expect(page).toMatch(
        new RegExp(`<a[^>]*href="/admin/disputes"[^>]*>.*?${text.admin.disputes.detail.back}</a>`),
      );
      // The summary's five facts and the two sides, under the page's own names (unseen).
      const detail = text.admin.disputes.detail;
      for (const name of [
        detail.reason,
        detail.opened,
        detail.job,
        detail.customer,
        detail.pro,
        detail.customerReport,
        detail.proReply,
      ]) {
        expect(page).toContain(`<span class="invisible">${name}</span>`);
      }
      expect(page).not.toMatch(/ animate-pulse/);
      expect(requestsTo(fetchMock.mock.calls, DETAIL)).toHaveLength(0);
    },
  );

  it("is laid out as the page is, so the summary does not move when the record arrives", async () => {
    api(() => Response.json(dispute()));
    const loading = decoded(renderToStaticMarkup(await DisputeLoading()));
    const page = await render();

    expect(classesAt(loading, /^<div[^>]*>/)).toEqual(classesAt(page, /^<div[^>]*>/));
    expect(layout(classesAt(loading, /<a[^>]*href="\/admin\/disputes"[^>]*>/))).toEqual(
      layout(classesAt(page, /<a[^>]*href="\/admin\/disputes"[^>]*>/)),
    );
    expect(layout(classesAt(loading, /<div[^>]*data-part="summary"[^>]*>/))).toEqual(
      layout(classesAt(page, /<div[^>]*>(?=<div[^>]*><h1)/)),
    );
    // The facts: the page's own two columns.
    expect(layout(classesAt(loading, /<div class="grid grid-cols-\[auto[^>]*>/))).toEqual(
      layout(classesAt(page, /<dl[^>]*>/)),
    );
    expect(classesAt(loading, /<div class="grid gap-6[^>]*>/)).toEqual(
      classesAt(page, /<div class="grid gap-6[^>]*>/),
    );
  });
});
