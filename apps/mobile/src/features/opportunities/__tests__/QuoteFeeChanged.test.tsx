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

/** The review of a filled quote ($100 or `price`, 1 h) under the fee `rate`, or its form alone. */
async function openReview({ rate = OLD, price = "100", review = true } = {}): Promise<QueryClient> {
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
  if (!review) return client;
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

/** The next read of the opportunity, answered with a fee when the test chooses. */
function deferredRead() {
  let answer: ((value: OpportunityDetail) => void) | undefined;
  jest.mocked(apiGet).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        answer = resolve as (value: OpportunityDetail) => void;
      }),
  );
  return async (rate: number) => {
    await act(async () => answer?.(detail({ take_rate_bps: rate })));
    await settle();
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
const UNSURE = {
  en: "We couldn't confirm that your quote was sent. Check it before you send it again.",
  es: "No pudimos confirmar que tu cotización se envió. Compruébalo antes de volver a enviarla.",
} as const;
/** The body of a new fee's notice while an earlier send may be stored. */
const UNSURE_FEE = {
  en: (payout: string) =>
    `We couldn't confirm that your earlier try was sent. With this fee you'll receive $${payout}. ` +
    "Check your quote before you send it again.",
  es: (payout: string) =>
    "No pudimos confirmar que tu envío anterior llegó. " +
    `Con esta comisión recibirás ${payout.replace(".", ",")}${NBSP}US$. ` +
    "Revisa tu cotización antes de volver a enviarla.",
} as const;
const FEE_TITLE = {
  en: (rate: number) => `John's fee is now ${rate}%`,
  es: (rate: number) => `La comisión de John ahora es ${rate}${NBSP}%`,
} as const;
const UNSURE_CLOSED = {
  en: [
    "This request is no longer available",
    "We couldn't confirm that your quote was sent. If it was, we'll let you know if the customer accepts.",
    "See opportunities",
  ],
  es: [
    "Esta solicitud ya no está disponible",
    "No pudimos confirmar que tu cotización se envió. Si se envió, te avisaremos si el cliente la acepta.",
    "Ver oportunidades",
  ],
} as const;
/** The form closed by a read's 404: the pro may have quoted already, so it says nothing of that. */
const GONE = {
  en: ["This request is no longer available", "You can't quote it anymore.", "See opportunities"],
  es: ["Esta solicitud ya no está disponible", "Ya no puedes cotizarla.", "Ver oportunidades"],
} as const;
/** The form closed by the API's refusal of this very send. */
const REFUSED_SEND = {
  en: [
    "This request is no longer available",
    "It closed before your quote went out, so nothing was sent.",
    "See opportunities",
  ],
  es: [
    "Esta solicitud ya no está disponible",
    "Se cerró antes de que saliera tu cotización, así que no se envió nada.",
    "Ver oportunidades",
  ],
} as const;
/** Any way to say that the quote did not go out, in both languages. */
const NOT_SENT =
  /hasn't been sent|wasn't sent|nothing was sent|couldn't send|no se ha enviado|no se envió nada|no pudimos enviar/i;

/** Everything a tree draws or only a screen reader says, in order, each once. */
const said = (tree: unknown): string[] => [...new Set(spokenIn(tree))];

function spokenIn(node: unknown): string[] {
  if (typeof node === "string") return [node];
  if (Array.isArray(node)) return node.flatMap(spokenIn);
  if (!node) return [];
  const { props, children } = node as { props: Record<string, unknown>; children: unknown };
  const spoken = [props.accessibilityLabel, props.accessibilityHint];
  return [
    ...spoken.filter((text): text is string => typeof text === "string"),
    ...spokenIn(children),
  ];
}

let announced: jest.SpyInstance;

const spoken = () => announced.mock.calls.map(([text]) => String(text));
const everything = () => [...said(screen.toJSON()), ...spoken()].join("\n");
/** Every later read of the opportunity answers 404. */
const gone = () => jest.mocked(apiGet).mockRejectedValue(new ApiError(404, "not_found"));
const readGone = async (client: QueryClient) => {
  gone();
  await act(async () => client.refetchQueries({ queryKey: opportunityQueryKey(DISPATCH_ID) }));
  await settle();
};
const inLanguage = async (language: "en" | "es", run: () => Promise<void>) => {
  await act(() => i18n.changeLanguage(language));
  try {
    await run();
  } finally {
    await act(() => i18n.changeLanguage("en"));
  }
};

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

  it("with no fee the app can read, says it couldn't confirm the send, then the fee the read brings", async () => {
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
    expect(notice()).toHaveTextContent(FEE_TITLE.en(25) + UNSURE_FEE.en("75.00"));
    expect(screen.queryByTestId("quote-send-failed")).toBeNull();
  });

  it("closes when the opportunity was denied while the quote was out", async () => {
    const client = await openReview();
    const post = deferredPost();
    await press("quote-send");
    await act(async () => denyOpportunity(client, DISPATCH_ID));
    await settle();
    await post.fail(feeChanged());

    expect(said(screen.toJSON())).toEqual(GONE.en);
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

  it("gives a second fee its whole second when it lands inside the first one's", async () => {
    const client = await openReview();
    await readAgain(client, NEW);
    await elapse(600);
    await readAgain(client, 3000);

    // The first fee's second ends here.
    await elapse(FEE_READ_MS - 600);
    await press("quote-send");
    await elapse(599);
    await press("quote-send");
    expect(apiPost).not.toHaveBeenCalled();
    await elapse(1);
    await press("quote-send");
    expect(sentBodies()).toEqual([expect.objectContaining({ fee_rate_bps: 3000 })]);
  });

  it("says nothing when the fee is the same", async () => {
    const client = await openReview();
    await readAgain(client, OLD);
    expect(notice()).toBeNull();
    expect(announced).not.toHaveBeenCalled();

    await press("quote-send");
    expect(sentBodies()[0]).toMatchObject({ fee_rate_bps: OLD });
  });

  it.each([
    { first: "a read", back: OLD, fee: "15%", payout: "$85.00" },
    { first: "a read", back: 2000, fee: "20%", payout: "$80.00" },
    { first: "the refusal", back: OLD, fee: "15%", payout: "$85.00" },
    { first: "the refusal", back: 2000, fee: "20%", payout: "$80.00" },
  ])(
    "$first lowers the fee to 10%, then a read says $fee: news again, with its own second",
    async ({ first, back, fee, payout }) => {
      const client = first === "a read" ? await openReview() : await openRefused(1000);
      if (first === "a read") await readAgain(client, 1000);
      const before = sentBodies().length;
      expect(notice()).toHaveTextContent("John's fee is now 10%", { exact: false });
      expect(summaryText()).toHaveTextContent("you'll receive $90.00", { exact: false });
      await elapse(5000);
      expect(announced).toHaveBeenCalledTimes(1);

      await readAgain(client, back);
      const news =
        `John's fee is now ${fee}. Your quote hasn't been sent. ` +
        `With this fee you'll receive ${payout}. Check it before you send it.`;
      expect(notice()).toHaveTextContent(news.replace("%. ", "%"));
      expect(summaryText()).toHaveTextContent(`you'll receive ${payout}`, { exact: false });
      expect(announced.mock.calls.slice(1).map(([text]) => text)).toEqual([news]);
      expect(screen.getByTestId("quote-send")).toBeEnabled();

      await press("quote-send");
      await elapse(FEE_READ_MS - 1);
      await press("quote-send");
      expect(sentBodies()).toHaveLength(before);
      await elapse(1);
      expect(sentBodies()).toHaveLength(before);
      await press("quote-send");
      expect(sentBodies().slice(before)).toEqual([expect.objectContaining({ fee_rate_bps: back })]);
    },
  );

  it("says it when the read after the refusal lands seconds later with the fee of before", async () => {
    await openReview();
    const late = deferredRead();
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged(1000));
    await press("quote-send");
    expect(notice()).toHaveTextContent("John's fee is now 10%", { exact: false });
    await elapse(3000);
    expect(announced).toHaveBeenCalledTimes(1);

    await late(OLD);
    expect(notice()).toHaveTextContent("John's fee is now 15%", { exact: false });
    expect(announced).toHaveBeenCalledTimes(2);
    await elapse(100);
    await press("quote-send");
    expect(sentBodies()).toHaveLength(1);
    await elapse(FEE_READ_MS - 100);
    await press("quote-send");
    expect(sentBodies().map((body) => body.fee_rate_bps)).toEqual([OLD, OLD]);
  });

  it("explains the refusal even when the read after it has the fee of before at once", async () => {
    await openReview();
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged(1000));
    answerReads(OLD);
    await press("quote-send");

    expect(notice()).toHaveTextContent("John's fee is now 15%", { exact: false });
    await press("quote-send");
    expect(sentBodies()).toHaveLength(1);
    await elapse(FEE_READ_MS);
    await press("quote-send");
    expect(sentBodies()).toHaveLength(2);
  });

  it("counts a second refusal back to the first fee as news", async () => {
    await openRefused(1000);
    await elapse(FEE_READ_MS);
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged(OLD));
    answerReads(OLD);
    await press("quote-send");

    expect(notice()).toHaveTextContent("John's fee is now 15%", { exact: false });
    await elapse(FEE_READ_MS - 1);
    await press("quote-send");
    expect(sentBodies()).toHaveLength(2);
    await elapse(1);
    await press("quote-send");
    expect(sentBodies().map((body) => body.fee_rate_bps)).toEqual([OLD, 1000, OLD]);
  });

  it("replaces an older failure, and that failure does not come back with Send", async () => {
    const client = await openReview();
    jest.mocked(apiPost).mockRejectedValueOnce(new NetworkError(false));
    await press("quote-send");
    expect(screen.getByTestId("quote-send")).toHaveTextContent("Try again");

    await readAgain(client, NEW);
    expect(notice()).toHaveTextContent(FEE_TITLE.en(25) + UNSURE_FEE.en("75.00"));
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
    expect(notice()).toHaveTextContent(FEE_TITLE.en(25) + UNSURE_FEE.en("75.00"));
    expect(summaryText()).toHaveTextContent("you'll receive $75.00", { exact: false });
  });

  it("a press while a read is out sends the fee on screen at once, and that read never lands", async () => {
    const client = await openReview();
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged(NEW));
    const late = deferredRead();
    await press("quote-send");
    await elapse(FEE_READ_MS);
    const post = deferredPost();
    await press("quote-send");
    expect(sentBodies().map((body) => body.fee_rate_bps)).toEqual([OLD, NEW]);
    // Nothing is read over the send: the read that was out is over, and no other one started.
    expect(client.isFetching({ queryKey: opportunityQueryKey(DISPATCH_ID) })).toBe(0);
    const reads = jest.mocked(apiGet).mock.calls.length;

    await late(3000);
    expect(cachedDetail(client)?.take_rate_bps).toBe(NEW);
    expect(summaryText()).toHaveTextContent("you'll receive $75.00", { exact: false });
    answerReads(NEW);
    await post.fail(new NetworkError(true));
    expect(jest.mocked(apiGet).mock.calls.length).toBe(reads + 1);
    expect(cachedDetail(client)?.take_rate_bps).toBe(NEW);
    expect(notice()).toBeNull();
    expect(screen.getByTestId("quote-send-failed")).toHaveTextContent(UNSURE.en);
  });
});

describe("a fee that changes while the pro edits the quote (#941)", () => {
  it.each([
    { language: "en", payout: "$75.00", words: NOTICE_EN },
    { language: "es", payout: `75,00${NBSP}US$`, words: NOTICE_ES },
  ] as const)(
    "the next review says it, with its own second ($language)",
    ({ language, payout, words }) =>
      inLanguage(language, async () => {
        const client = await openReview();
        expect(notice()).toBeNull();
        await press("quote-edit");
        await readAgain(client, NEW);
        expect(spoken()).toEqual([]);

        await press("quote-review");
        expect(notice()).toHaveTextContent(words);
        expect(summaryText()).toHaveTextContent(payout, { exact: false });
        expect(spoken()).toEqual([words.replace(/%(?=\p{Lu})/u, "%. ")]);

        await elapse(FEE_READ_MS - 1);
        expect(screen.getByTestId("quote-send")).toBeEnabled();
        await press("quote-send");
        expect(apiPost).not.toHaveBeenCalled();
        await elapse(1);
        await press("quote-send");
        expect(sentBodies()).toEqual([expect.objectContaining({ fee_rate_bps: NEW })]);
      }),
  );

  it("goes by the last review, not the first, and says nothing when the fee is that one", async () => {
    const client = await openReview();
    await press("quote-edit");
    await readAgain(client, NEW);
    await readAgain(client, OLD);
    await press("quote-review");
    expect(notice()).toBeNull();

    await press("quote-edit");
    await readAgain(client, NEW);
    await press("quote-review");
    expect(notice()).toHaveTextContent(NOTICE_EN);

    // Said once: the review after it has the same fee.
    await press("quote-edit");
    await press("quote-review");
    expect(notice()).toBeNull();

    await press("quote-edit");
    await readAgain(client, OLD);
    await press("quote-review");
    expect(notice()).toHaveTextContent("John's fee is now 15%", { exact: false });
    expect(announced).toHaveBeenCalledTimes(2);
  });

  it("goes by the fee the review was left with, when that one changed on screen", async () => {
    const client = await openReview();
    await readAgain(client, NEW);
    expect(notice()).toHaveTextContent(NOTICE_EN);
    await press("quote-edit");
    await press("quote-review");
    expect(notice()).toBeNull();

    await press("quote-edit");
    await readAgain(client, OLD);
    await press("quote-review");
    expect(notice()).toHaveTextContent("John's fee is now 15%", { exact: false });
  });

  it("says nothing on the first review, whatever the form read before it", async () => {
    const client = await openReview({ rate: OLD, review: false });
    await readAgain(client, NEW);
    await press("quote-review");

    expect(summaryText()).toHaveTextContent("you'll receive $75.00", { exact: false });
    expect(notice()).toBeNull();
    await press("quote-send");
    expect(sentBodies()).toEqual([expect.objectContaining({ fee_rate_bps: NEW })]);
  });

  it.each(["back", "a refused Review", "a 422"] as const)(
    "still knows the last review after %s",
    async (way) => {
      const client = await openReview();
      if (way === "a 422") {
        jest.mocked(apiPost).mockRejectedValueOnce(new ApiError(422, "validation_error"));
        await press("quote-send");
      } else if (way === "back") {
        expect(navigation.attemptLeave()).toBe(false);
        await settle();
      } else {
        await press("quote-edit");
        await typeInto("quote-price", "");
        await press("quote-review");
      }
      expect(screen.getByTestId("quote-form")).toBeTruthy();
      await readAgain(client, NEW);
      await typeInto("quote-price", "100");
      if (way === "a 422") await press("quote-hours-increment");

      await press("quote-review");
      expect(notice()).toHaveTextContent(NOTICE_EN);
    },
  );

  it.each(["en", "es"] as const)(
    "after a lost send, never says that the quote wasn't sent (%s)",
    (language) =>
      inLanguage(language, async () => {
        const client = await openReview();
        jest.mocked(apiPost).mockRejectedValueOnce(new NetworkError(true));
        await press("quote-send");
        await press("quote-edit");
        await readAgain(client, NEW);
        await press("quote-review");

        expect(notice()).toHaveTextContent(FEE_TITLE[language](25) + UNSURE_FEE[language]("75.00"));
        expect(everything()).not.toMatch(NOT_SENT);
      }),
  );
});

describe("a form that the opportunity closed (#941)", () => {
  it.each([
    { language: "en", when: "opened from a link" },
    { language: "es", when: "opened from a link" },
    { language: "en", when: "with a quote in review" },
    { language: "es", when: "with a quote in review" },
  ] as const)(
    "a read's 404 before any send never says that nothing was sent: $when ($language)",
    ({ language, when }) =>
      inLanguage(language, async () => {
        if (when === "opened from a link") {
          gone();
          await renderWithQuery(<QuoteFormScreen />, newQueryClient());
          await settle();
        } else await readGone(await openReview());

        expect(said(screen.toJSON())).toEqual(GONE[language]);
        expect(everything()).not.toMatch(NOT_SENT);
        expect(apiPost).not.toHaveBeenCalled();
      }),
  );

  it.each(["en", "es"] as const)(
    "the API's refusal of this very send says that nothing was sent (%s)",
    (language) =>
      inLanguage(language, async () => {
        await openReview();
        jest.mocked(apiPost).mockRejectedValueOnce(new ApiError(409, "not_quotable"));
        gone();
        await press("quote-send");
        expect(said(screen.toJSON())).toEqual(REFUSED_SEND[language]);
      }),
  );
});

describe("a 409 whose reason the app can't read (#943)", () => {
  const cases = (["en", "es"] as const).flatMap((language) => [
    { language, body: "cut or empty", code: undefined },
    { language, body: "with an unknown code", code: "other_conflict" },
  ]);

  /** The review whose next send gets that 409. */
  async function openConflict(code: string | undefined) {
    const client = await openReview();
    jest.mocked(apiPost).mockRejectedValueOnce(new ApiError(409, code));
    return client;
  }
  const listed = (client: QueryClient) =>
    flattenOpportunities(client.getQueryData(OPPORTUNITIES_QUERY_KEY)).map((i) => i.dispatch_id);

  it.each(cases)(
    "body $body, still open: couldn't confirm it, reads it again, sends nothing more ($language)",
    ({ language, code }) =>
      inLanguage(language, async () => {
        const client = await openConflict(code);
        const reads = jest.mocked(apiGet).mock.calls.length;
        await press("quote-send");

        expect(screen.getByTestId("quote-send-failed")).toHaveTextContent(UNSURE[language]);
        expect(everything()).not.toMatch(NOT_SENT);
        expect(jest.mocked(apiGet).mock.calls.length).toBe(reads + 1);
        expect(listed(client)).toContain(DISPATCH_ID);
        expect(cachedDetail(client)).toBeDefined();
        await elapse(60_000);
        expect(apiPost).toHaveBeenCalledTimes(1);
      }),
  );

  it.each(cases)(
    "body $body, the reason being the fee: the read after it says the new one ($language)",
    ({ language, code }) =>
      inLanguage(language, async () => {
        await openConflict(code);
        answerReads(NEW);
        await press("quote-send");

        expect(notice()).toHaveTextContent(FEE_TITLE[language](25) + UNSURE_FEE[language]("75.00"));
        expect(everything()).not.toMatch(NOT_SENT);
        expect(apiPost).toHaveBeenCalledTimes(1);
      }),
  );

  it.each(cases)(
    "body $body, then a read's 404: still couldn't confirm it ($language)",
    ({ language, code }) =>
      inLanguage(language, async () => {
        await openConflict(code);
        gone();
        await press("quote-send");

        expect(said(screen.toJSON())).toEqual(UNSURE_CLOSED[language]);
        expect(everything()).not.toMatch(NOT_SENT);
        expect(apiPost).toHaveBeenCalledTimes(1);
      }),
  );

  it("the pro sends it again, and the API's known answer ends the doubt", async () => {
    await openConflict(undefined);
    await press("quote-send");
    jest.mocked(apiPost).mockRejectedValueOnce(new ApiError(409, "quote_exists"));
    await press("quote-send");
    expect(screen.getByTestId("quote-closed-alreadyQuoted")).toBeTruthy();
    expect(apiPost).toHaveBeenCalledTimes(2);
  });
});

describe("a send with no clear answer (#884)", () => {
  /** The review whose send got no answer; every read after it fails too, until the test says. */
  async function openUnsure() {
    const client = await openReview();
    jest.mocked(apiPost).mockRejectedValueOnce(new NetworkError(true));
    jest.mocked(apiGet).mockRejectedValue(new NetworkError(false));
    await press("quote-send");
    return client;
  }

  it.each(["en", "es"] as const)(
    "says that it couldn't confirm it, reads the opportunity again, and sends nothing (%s)",
    (language) =>
      inLanguage(language, async () => {
        const client = await openReview();
        const reads = jest.mocked(apiGet).mock.calls.length;
        jest.mocked(apiPost).mockRejectedValueOnce(new NetworkError(true));
        await press("quote-send");

        expect(screen.getByTestId("quote-send-failed")).toHaveTextContent(UNSURE[language]);
        expect(jest.mocked(apiGet).mock.calls.length).toBe(reads + 1);
        await elapse(60_000);
        expect(apiPost).toHaveBeenCalledTimes(1);

        // Another fee: news, but nothing that says the quote didn't go out, drawn or spoken.
        await readAgain(client, NEW);
        const title = FEE_TITLE[language](25);
        expect(notice()).toHaveTextContent(title + UNSURE_FEE[language]("75.00"));
        expect(spoken()).toEqual([`${title}. ${UNSURE_FEE[language]("75.00")}`]);
        expect(everything()).not.toMatch(NOT_SENT);
        await press("quote-send");
        expect(apiPost).toHaveBeenCalledTimes(1);
      }),
  );

  it("ends on the quote the API already has when the pro sends it again", async () => {
    await openUnsure();
    expect(screen.getByTestId("quote-send-failed")).toHaveTextContent(UNSURE.en);
    jest.mocked(apiPost).mockRejectedValueOnce(new ApiError(409, "quote_exists"));
    await press("quote-send");

    expect(said(screen.toJSON())).toEqual([
      "You already quoted this request",
      "There is one quote per pro on each request. We'll let you know if the customer accepts.",
      "See opportunities",
    ]);
  });

  it.each([
    { language: "en", when: "while the quote is out" },
    { language: "es", when: "while the quote is out" },
    { language: "en", when: "after the answer was lost" },
    { language: "es", when: "after the answer was lost" },
  ] as const)("a 404 $when never says that nothing was sent ($language)", ({ language, when }) =>
    inLanguage(language, async () => {
      const client = await openReview();
      const post = deferredPost();
      await press("quote-send");
      const reads = jest.mocked(apiGet).mock.calls.length;
      gone();
      if (when === "while the quote is out") {
        await act(async () =>
          client.refetchQueries({ queryKey: opportunityQueryKey(DISPATCH_ID) }),
        );
        await settle();
      }
      await post.fail(new NetworkError(true));

      expect(jest.mocked(apiGet).mock.calls.length).toBeGreaterThan(reads);
      expect(said(screen.toJSON())).toEqual(UNSURE_CLOSED[language]);
      expect(everything()).not.toMatch(NOT_SENT);
      expect(apiPost).toHaveBeenCalledTimes(1);
    }),
  );

  it("still knows it when the form was closed and opened again, and the API then says 404", async () => {
    const client = await openUnsure();
    await screen.unmount();
    let refuse: (error: unknown) => void = () => undefined;
    jest.mocked(apiGet).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          refuse = reject;
        }),
    );
    await act(async () => client.invalidateQueries({ queryKey: opportunityQueryKey(DISPATCH_ID) }));
    await renderWithQuery(<QuoteFormScreen />, client);
    await settle();
    await act(async () => refuse(new ApiError(404, "not_found")));
    await settle();

    expect(said(screen.toJSON())).toEqual(UNSURE_CLOSED.en);
  });

  it("the API closing the request on the next send proves nothing to the pro either", async () => {
    await openUnsure();
    jest.mocked(apiPost).mockRejectedValueOnce(new ApiError(409, "not_quotable"));
    await press("quote-send");
    expect(said(screen.toJSON())).toEqual(UNSURE_CLOSED.en);
  });

  it.each([
    { language: "en", then: "the read after it already answers 404" },
    { language: "es", then: "the read after it already answers 404" },
    { language: "en", then: "it closes while the notice is up" },
    { language: "es", then: "it closes while the notice is up" },
  ] as const)(
    "a lost send, then a refusal of the next one: $then ($language)",
    ({ language, then }) =>
      inLanguage(language, async () => {
        // The app gives up on the first send before the API reaches it. The second one is refused
        // for its fee, and only then does the API store the first.
        const client = await openReview();
        jest.mocked(apiPost).mockRejectedValueOnce(new NetworkError(true));
        answerReads(NEW);
        await press("quote-send");
        expect(notice()).toHaveTextContent(FEE_TITLE[language](25) + UNSURE_FEE[language]("75.00"));
        await elapse(FEE_READ_MS);

        jest.mocked(apiPost).mockRejectedValueOnce(feeChanged(OLD));
        if (then === "the read after it already answers 404") gone();
        else answerReads(OLD);
        await press("quote-send");
        expect(sentBodies().map((body) => body.fee_rate_bps)).toEqual([OLD, NEW]);
        if (then === "it closes while the notice is up") {
          const fee = FEE_TITLE[language](15);
          expect(notice()).toHaveTextContent(fee + UNSURE_FEE[language]("85.00"));
          expect(spoken().at(-1)).toBe(`${fee}. ${UNSURE_FEE[language]("85.00")}`);
          expect(everything()).not.toMatch(NOT_SENT);
          gone();
          await act(async () =>
            client.refetchQueries({ queryKey: opportunityQueryKey(DISPATCH_ID) }),
          );
          await settle();
        }

        expect(said(screen.toJSON())).toEqual(UNSURE_CLOSED[language]);
        expect(everything()).not.toMatch(NOT_SENT);
        expect(apiPost).toHaveBeenCalledTimes(2);
      }),
  );

  it("a lost send, then the pro goes on after the refusal: still unsure on the next lost one", async () => {
    await openUnsure();
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged());
    answerReads(NEW);
    await press("quote-send");
    await press("quote-edit");
    await press("quote-review");
    // The news is over, the doubt is not.
    expect(notice()).toBeNull();
    expect(screen.getByTestId("quote-send-failed")).toHaveTextContent(UNSURE.en);
    expect(screen.getByTestId("quote-send")).toHaveTextContent("Try again");
  });

  it("every send refused for the fee, then a read's 404: says only that it can't be quoted", async () => {
    const client = await openRefused();
    expect(notice()).toHaveTextContent(NOTICE_EN);
    await elapse(FEE_READ_MS);
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged(3000));
    answerReads(3000);
    await press("quote-send");
    expect(notice()).toHaveTextContent("Your quote hasn't been sent.", { exact: false });

    // Another phone can have stored a quote after the last refusal.
    await readGone(client);
    expect(said(screen.toJSON())).toEqual(GONE.en);
  });

  it.each(["no answer yet", "a 201"] as const)(
    "a form opened again over a send still out knows of it: %s, then a 404",
    async (answer) => {
      // Android makes the screen again when the font size changes; the send goes on without it.
      const client = await openReview();
      let store: (quote: SentQuote) => void = () => undefined;
      jest.mocked(apiPost).mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            store = resolve as (quote: SentQuote) => void;
          }),
      );
      await press("quote-send");
      await screen.unmount();
      await renderWithQuery(<QuoteFormScreen />, client);
      await settle();

      gone();
      if (answer === "a 201") await act(async () => store(sentQuote));
      else
        await act(async () =>
          client.refetchQueries({ queryKey: opportunityQueryKey(DISPATCH_ID) }),
        );
      await settle();
      expect(said(screen.toJSON())).toEqual(UNSURE_CLOSED.en);
    },
  );
});
