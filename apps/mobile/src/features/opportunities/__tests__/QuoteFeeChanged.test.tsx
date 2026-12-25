import type { QueryClient } from "@tanstack/react-query";
import { act, fireEvent, screen } from "@testing-library/react-native";
import { AccessibilityInfo, Alert } from "react-native";

import { ApiError, apiGet, apiPost, NetworkError } from "@/api";
import { moveAccessibilityFocus } from "@/components/ui/focus";
import i18n from "@/i18n";

import {
  denyOpportunity,
  flattenOpportunities,
  OPPORTUNITIES_QUERY_KEY,
} from "../../pro-home/useOpportunities";
import type { QuoteCreate } from "../quoteDraft";
import { QuoteFormScreen } from "../QuoteFormScreen";
import { FEE_READ_MS } from "../QuoteReviewStep";
import { opportunityQueryKey, type OpportunityDetail } from "../useOpportunity";
import type { SentQuote } from "../useSendQuote";
import {
  detail,
  DISPATCH_ID,
  fakeClock,
  hoursFromNow,
  navigation,
  newQueryClient,
  NOW,
  page,
  renderWithQuery,
  summary,
} from "./helpers";

jest.mock("@/api", () => ({
  ...jest.requireActual("../../../api/errors"),
  apiGet: jest.fn(),
  apiPost: jest.fn(),
  sessionGeneration: () => 1,
}));
jest.mock("@/components/ui/focus", () => ({
  ...jest.requireActual("../../../components/ui/focus"),
  moveAccessibilityFocus: jest.fn(),
}));
jest.mock("expo-router", () => jest.requireActual("./helpers").routerMock);
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

const SCOPE = "Paint the hallway and two bedrooms, two coats.";
const OLD = 1500;
const NEW = 2500;

/** The API's refusal (`FeeRateChangedError`): the code, and the pro's fee now beside it. */
const feeChanged = (rate: number = NEW) =>
  new ApiError(409, "fee_rate_changed", undefined, { fee_rate_bps: rate });

const sentQuote: SentQuote = {
  id: "00000000-0000-4000-8000-000000000884",
  amount_cents: 10_000,
  scope: SCOPE,
  approach: null,
  duration_minutes: 60,
  proposed_start_at: hoursFromNow(48),
  expires_at: hoursFromNow(24),
  status: "pending",
  created_at: new Date(NOW).toISOString(),
  pro_payout_cents: 7500,
  platform_fee_cents: 2500,
};

/** What is due now, the cache's word to its screens included, and what that starts. */
const settle = () =>
  act(async () => {
    for (let turn = 0; turn < 5; turn += 1) await jest.advanceTimersByTimeAsync(0);
  });
const elapse = (ms: number) => act(async () => jest.advanceTimersByTimeAsync(ms));

const press = async (testID: string) => {
  await fireEvent.press(screen.getByTestId(testID));
  await settle();
};
const typeInto = (testID: string, text: string) =>
  fireEvent.changeText(screen.getByTestId(testID), text);

/** Every later read of the opportunity answers with this fee. */
const answerReads = (rate: number) =>
  jest.mocked(apiGet).mockResolvedValue(detail({ take_rate_bps: rate }));

/** The opportunity read again somewhere, with this fee. */
const readAgain = async (client: QueryClient, rate: number) => {
  answerReads(rate);
  await act(async () => client.refetchQueries({ queryKey: opportunityQueryKey(DISPATCH_ID) }));
  await settle();
};

/** The review of a filled quote ($100 or `price`, 1 h) under the fee `rate`. */
async function openReview({ rate = OLD, price = "100" } = {}): Promise<QueryClient> {
  const client = newQueryClient();
  client.setQueryData(OPPORTUNITIES_QUERY_KEY, {
    pages: [page([summary(1, { dispatch_id: DISPATCH_ID }), summary(2)])],
    pageParams: [undefined],
  });
  client.setQueryData(opportunityQueryKey(DISPATCH_ID), detail({ take_rate_bps: rate }));
  answerReads(rate);
  await renderWithQuery(<QuoteFormScreen />, client);
  await settle();
  await typeInto("quote-price", price);
  await typeInto("quote-scope", SCOPE);
  await press("quote-hours-increment");
  await press("quote-review");
  expect(screen.getByTestId("quote-review-step")).toBeTruthy();
  return client;
}

/** A POST the test answers when it chooses. */
function deferredPost() {
  let settlers: { answer: (quote: SentQuote) => void; fail: (error: unknown) => void } | undefined;
  jest.mocked(apiPost).mockImplementationOnce(
    () =>
      new Promise((resolve, reject) => {
        settlers = { answer: resolve as (quote: SentQuote) => void, fail: reject };
      }),
  );
  return {
    fail: async (error: unknown) => {
      await act(async () => settlers?.fail(error));
      await settle();
    },
  };
}

/** The review whose send was just refused for the fee, `rate` being the pro's now. */
async function openRefused(rate: number = NEW, options: { rate?: number; price?: string } = {}) {
  const client = await openReview(options);
  jest.mocked(apiPost).mockRejectedValueOnce(feeChanged(rate));
  answerReads(rate);
  await press("quote-send");
  return client;
}

const notice = () => screen.queryByTestId("quote-fee-changed");
const summaryText = () => screen.getByTestId("quote-review-summary");
const sentBodies = () =>
  jest.mocked(apiPost).mock.calls.map(([, body]) => body as unknown as QuoteCreate);
const cachedDetail = (client: QueryClient) =>
  client.getQueryData<OpportunityDetail>(opportunityQueryKey(DISPATCH_ID));

const NOTICE_EN =
  "John's fee is now 25%" +
  "Your quote hasn't been sent. With this fee you'll receive $75.00. Check it before you send it.";
const NBSP = "\u00A0";
const NOTICE_ES =
  `La comisión de John ahora es 25${NBSP}%` +
  `Tu cotización no se ha enviado. Con esta comisión recibirás 75,00${NBSP}US$. ` +
  "Revísala antes de enviarla.";

let announced: jest.SpyInstance;

beforeEach(() => {
  fakeClock();
  navigation.reset();
  jest.mocked(apiGet).mockReset();
  jest.mocked(apiPost).mockReset().mockResolvedValue(sentQuote);
  jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  announced = jest
    .spyOn(AccessibilityInfo, "announceForAccessibilityWithOptions")
    .mockImplementation(() => undefined);
  jest.mocked(moveAccessibilityFocus).mockClear();
});

afterEach(() => {
  jest.useRealTimers();
  jest.mocked(Alert.alert).mockRestore();
  announced.mockRestore();
});

describe("a quote refused for its fee (#884)", () => {
  it("says the fee now, keeps the quote, and sends it again only when the pro does", async () => {
    const client = await openRefused();

    expect(notice()).toHaveTextContent(NOTICE_EN);
    expect(summaryText()).toHaveTextContent("Send quote for $100.00 · you'll receive $75.00");
    expect(screen.getByTestId("quote-review-scope")).toHaveTextContent(SCOPE, { exact: false });
    expect(screen.queryByTestId("quote-send-failed")).toBeNull();
    expect(screen.queryByTestId("quote-closed-gone")).toBeNull();
    expect(screen.getByTestId("quote-send")).toHaveTextContent("Send quote");
    // The opportunity is still the pro's: listed, cached, with the fee now.
    expect(
      flattenOpportunities(client.getQueryData(OPPORTUNITIES_QUERY_KEY)).map((i) => i.dispatch_id),
    ).toContain(DISPATCH_ID);
    expect(cachedDetail(client)?.take_rate_bps).toBe(NEW);

    await elapse(60_000);
    expect(apiPost).toHaveBeenCalledTimes(1);

    await press("quote-send");
    expect(apiPost).toHaveBeenCalledTimes(2);
    const [first, second] = sentBodies();
    expect(first).toMatchObject({ amount_cents: 10_000, scope: SCOPE, fee_rate_bps: OLD });
    // The same quote, the fee alone being another: nothing worked out here goes out.
    expect(second).toEqual({ ...first, fee_rate_bps: NEW });
    expect(Object.keys(second ?? {}).sort()).toEqual([
      "amount_cents",
      "duration_minutes",
      "fee_rate_bps",
      "proposed_start_at",
      "scope",
    ]);
    expect(screen.getByTestId("quote-sent-payout")).toHaveTextContent("You'll receive$75.00");
  });

  it("says it in Spanish", async () => {
    await act(() => i18n.changeLanguage("es"));
    try {
      await openRefused();
      expect(notice()).toHaveTextContent(NOTICE_ES);
      expect(summaryText()).toHaveTextContent(`recibirás 75,00${NBSP}US$`, { exact: false });
    } finally {
      await act(() => i18n.changeLanguage("en"));
    }
  });

  it.each([
    { from: OLD, to: NEW, price: "100", payout: "$75.00", fee: "25%" },
    { from: NEW, to: OLD, price: "100", payout: "$85.00", fee: "15%" },
    { from: OLD, to: 1250, price: "0.01", payout: "$0.01", fee: "12.5%" },
    { from: OLD, to: 1250, price: "0.04", payout: "$0.03", fee: "12.5%" },
    { from: OLD, to: 1250, price: "99.99", payout: "$87.49", fee: "12.5%" },
    { from: OLD, to: 0, price: "100", payout: "$100.00", fee: "0%" },
    { from: OLD, to: 10_000, price: "100", payout: "$0.00", fee: "100%" },
  ])(
    "shows one amount in the notice and the summary: $price at $fee",
    async ({ from, to, price, payout, fee }) => {
      await openRefused(to, { rate: from, price });

      const amountIn = (text: string, words: RegExp) => words.exec(text)?.[1];
      const textOf = (testID: string) => {
        const read = (node: unknown): string =>
          typeof node === "string"
            ? node
            : ((node as { children?: unknown[] }).children ?? []).map(read).join("");
        return read(screen.getByTestId(testID));
      };
      const inNotice = amountIn(textOf("quote-fee-changed"), /you'll receive (\S+)\. Check/);
      expect(inNotice).toBe(payout);
      expect(amountIn(textOf("quote-review-summary"), /you'll receive (\S+)$/)).toBe(inNotice);
      expect(textOf("quote-fee-changed")).toContain(`John's fee is now ${fee}Your quote`);
    },
  );

  it("announces it once, the read after it included, and moves no focus", async () => {
    const client = await openRefused();
    await readAgain(client, NEW);
    await elapse(5000);

    expect(announced.mock.calls.map(([text]) => text)).toEqual([
      "John's fee is now 25%. Your quote hasn't been sent. With this fee you'll receive $75.00. " +
        "Check it before you send it.",
    ]);
    expect(moveAccessibilityFocus).not.toHaveBeenCalled();
  });

  it("takes no tap meant for the old fee, then Send works", async () => {
    await openRefused();
    // Ignored, never disabled: nothing on screen or in a screen reader says Send can't be used.
    expect(screen.getByTestId("quote-send")).toBeEnabled();
    await press("quote-send");
    await elapse(FEE_READ_MS - 1);
    await press("quote-send");
    expect(screen.getByTestId("quote-send")).toBeEnabled();
    expect(apiPost).toHaveBeenCalledTimes(1);

    await elapse(1);
    await press("quote-send");
    expect(sentBodies()).toHaveLength(2);
    expect(sentBodies()[1]).toMatchObject({ fee_rate_bps: NEW });
  });

  it("says the newest fee when it changes once more", async () => {
    await openRefused();
    await elapse(FEE_READ_MS);
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged(3000));
    answerReads(3000);
    await press("quote-send");

    expect(notice()).toHaveTextContent("John's fee is now 30%", { exact: false });
    expect(summaryText()).toHaveTextContent("you'll receive $70.00", { exact: false });
    await press("quote-send");
    expect(apiPost).toHaveBeenCalledTimes(2);
    await elapse(FEE_READ_MS);
    await press("quote-send");
    expect(sentBodies()[2]).toMatchObject({ fee_rate_bps: 3000 });
  });

  it("shows the fee it carries when the read after it fails", async () => {
    await openReview();
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged());
    jest.mocked(apiGet).mockRejectedValue(new NetworkError(false));
    await press("quote-send");

    expect(notice()).toHaveTextContent(NOTICE_EN);
  });

  it("keeps every field on Edit, and the next review has nothing left to say", async () => {
    await openRefused();
    await press("quote-edit");
    expect(screen.getByTestId("quote-price").props.value).toBe("100");
    expect(screen.getByTestId("quote-scope").props.value).toBe(SCOPE);
    expect(screen.getByTestId("quote-hours-value")).toHaveTextContent("1 h");
    expect(screen.getByTestId("quote-payout-fee")).toHaveTextContent("John's fee 25%: $25.00");

    await press("quote-review");
    expect(notice()).toBeNull();
    await press("quote-send");
    expect(sentBodies()[1]).toMatchObject({ fee_rate_bps: NEW });
  });

  it("with no fee the app can show, says the send failed until the read brings the fee", async () => {
    await openReview();
    jest.mocked(apiPost).mockRejectedValueOnce(new ApiError(409, "fee_rate_changed"));
    let answer: (value: OpportunityDetail) => void = () => undefined;
    jest.mocked(apiGet).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answer = resolve as (value: OpportunityDetail) => void;
        }),
    );
    await press("quote-send");
    expect(screen.getByTestId("quote-send-failed")).toBeTruthy();
    expect(notice()).toBeNull();

    await act(async () => answer(detail({ take_rate_bps: NEW })));
    await settle();
    expect(notice()).toHaveTextContent(NOTICE_EN);
    expect(screen.queryByTestId("quote-send-failed")).toBeNull();
  });

  it("closes when the opportunity was denied while the quote was out", async () => {
    const client = await openReview();
    const post = deferredPost();
    await press("quote-send");
    await act(async () => denyOpportunity(client, DISPATCH_ID));
    await settle();
    await post.fail(feeChanged());

    expect(screen.getByTestId("quote-closed-gone")).toBeTruthy();
    expect(notice()).toBeNull();
    expect(cachedDetail(client)).toBeUndefined();
  });
});

describe("an opportunity read again with another fee during the review (#884)", () => {
  it("says so before anything is sent, and Send goes on with the new fee", async () => {
    const client = await openReview();
    expect(notice()).toBeNull();
    await readAgain(client, NEW);

    expect(notice()).toHaveTextContent(NOTICE_EN);
    expect(summaryText()).toHaveTextContent("Send quote for $100.00 · you'll receive $75.00");
    await press("quote-send");
    expect(apiPost).not.toHaveBeenCalled();
    await elapse(FEE_READ_MS);
    await press("quote-send");
    expect(sentBodies()).toHaveLength(1);
    expect(sentBodies()[0]).toMatchObject({ fee_rate_bps: NEW });
  });

  it("gives a fee that changes again under the notice its own second to be read", async () => {
    const client = await openReview();
    await readAgain(client, NEW);
    await elapse(FEE_READ_MS);
    await readAgain(client, 3000);
    expect(notice()).toHaveTextContent("John's fee is now 30%", { exact: false });
    await press("quote-send");
    expect(apiPost).not.toHaveBeenCalled();

    await elapse(FEE_READ_MS);
    await press("quote-send");
    expect(sentBodies()).toEqual([expect.objectContaining({ fee_rate_bps: 3000 })]);
  });

  it("says nothing when the fee is the same, or is back to the one agreed", async () => {
    const client = await openReview();
    await readAgain(client, OLD);
    expect(notice()).toBeNull();
    await readAgain(client, NEW);
    expect(notice()).toBeTruthy();
    await readAgain(client, OLD);
    expect(notice()).toBeNull();

    await press("quote-send");
    expect(sentBodies()[0]).toMatchObject({ fee_rate_bps: OLD });
  });

  it("replaces an older failure, and that failure does not come back with Send", async () => {
    const client = await openReview();
    jest.mocked(apiPost).mockRejectedValueOnce(new NetworkError(false));
    await press("quote-send");
    expect(screen.getByTestId("quote-send")).toHaveTextContent("Try again");

    await readAgain(client, NEW);
    expect(notice()).toBeTruthy();
    expect(screen.queryByTestId("quote-send-failed")).toBeNull();
    expect(screen.getByTestId("quote-send")).toHaveTextContent("Send quote");

    await elapse(FEE_READ_MS);
    const post = deferredPost();
    await press("quote-send");
    expect(notice()).toBeNull();
    expect(screen.queryByTestId("quote-send-failed")).toBeNull();
    expect(summaryText()).toHaveTextContent("you'll receive $75.00", { exact: false });

    // No answer: the pro went on with this fee, so what is said is the failure, not the fee.
    await post.fail(new NetworkError(true));
    expect(notice()).toBeNull();
    expect(screen.getByTestId("quote-send-failed")).toBeTruthy();
    await press("quote-send");
    expect(sentBodies()[2]).toMatchObject({ fee_rate_bps: NEW });
  });

  it("leaves the quote on its way as it was sent, and says it once the send failed", async () => {
    const client = await openReview();
    const post = deferredPost();
    await press("quote-send");
    await readAgain(client, NEW);
    expect(notice()).toBeNull();
    expect(summaryText()).toHaveTextContent("you'll receive $85.00", { exact: false });

    await post.fail(new NetworkError(false));
    expect(notice()).toHaveTextContent(NOTICE_EN);
    expect(summaryText()).toHaveTextContent("you'll receive $75.00", { exact: false });
  });
});
