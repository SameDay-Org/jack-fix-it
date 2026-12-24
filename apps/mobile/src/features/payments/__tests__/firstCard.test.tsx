import i18n from "@/i18n";

import {
  initPaymentSheet,
  initStripe,
  PaymentSheetError,
  presentPaymentSheet,
  resetPaymentSheetCustomer,
} from "@stripe/stripe-react-native";
import { QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, renderHook, screen, waitFor, within } from "@testing-library/react-native";
import { createElement, type PropsWithChildren } from "react";
import { AccessibilityInfo } from "react-native";

import { apiGet, apiPost, ApiError, NetworkError, SessionExpiredError } from "@/api";
import { dismissToast } from "@/components/ui/toast";

import { deferred } from "../../../api/__tests__/helpers";
import { PAYMENT_METHODS_QUERY_KEY } from "../../payment-methods/api";
import type { Wallet } from "../../payment-methods/cards";
import {
  cachedWallet,
  DEFAULT_PATH,
  NEW,
  SECRETS as SETUP_SECRETS,
  SETUP,
  SETUP_PATH,
  toast,
  VISA,
  WALLET_PATH,
} from "../../payment-methods/__tests__/helpers";
import {
  freezeClock,
  navigation,
  newQueryClient,
  renderWithQuery,
  REQUEST_ID,
} from "../../quotes/__tests__/helpers";
import { paymentStore, type PaymentSheetOut } from "../paymentStore";
import { claimSheet } from "../sheetLock";
import { usePayQuote } from "../usePayQuote";
import { jobQueryKey } from "../useRequestJob";
import {
  ACCEPT_PATH,
  ACCEPTED,
  api,
  App,
  callsTo,
  list,
  OTHER,
  PAYMENT_PATH,
  payTestId,
  QUOTE,
  resetPayments,
  resetWalletApi,
  routeApi,
  SECRETS,
  SHEET,
  signOut,
  type SessionDouble,
} from "./helpers";

jest.mock("@/api", () => {
  const session = { generation: 1, forget: new Set<() => void>() };
  return {
    ...jest.requireActual("../../../api/errors"),
    apiGet: jest.fn(),
    apiPost: jest.fn(),
    mockSession: session,
    onSignOut: (forget: () => void) => {
      session.forget.add(forget);
      return () => session.forget.delete(forget);
    },
    sessionGeneration: () => session.generation,
    isCurrentGeneration: (generation: number) => generation === session.generation,
  };
});
jest.mock("expo-router", () => jest.requireActual("../../quotes/__tests__/helpers").routerMock);
// The job notice and the request's cancel have their own suites; here the card pays alone.
jest.mock("@/features/jobs/JobBookedNotice", () => ({ JobBookedNotice: () => null }));
jest.mock("@/features/cancellation/CancelRequestEntry", () => ({ CancelRequestEntry: () => null }));
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);
// One instance for the component and the test (root __mocks__).
jest.mock("@stripe/stripe-react-native");
jest.mock("expo-haptics");
jest.mock("expo-notifications");

const session = jest.requireMock<{ mockSession: SessionDouble }>("@/api").mockSession;
// The whole quote screen and a payment walked through it, as the payment suite does.
jest.setTimeout(30_000);

type Presented = Awaited<ReturnType<typeof presentPaymentSheet>>;

const PAY_NAME = "Pay $180.50 for the quote from María P.";
const CONFIRMING = "Confirming your payment…";
const CARD_FIRST = "First, add a card. You'll confirm the payment next.";
const TOTAL = "Total $180.50. Opening payment.";
const WALLET_CHANGE = { mutationKey: ["payment-methods", "change"] };
const CANCELED: Presented = {
  error: { code: PaymentSheetError.Canceled, message: "The payment flow has been canceled" },
};
const CARDS_NOT_LOADED = "We couldn't load your cards";
const NO_CHARGE = "No charge was made. Please try again.";
const LOG_METHODS = ["log", "info", "warn", "error", "debug"] as const;

const payButton = () => screen.getByRole("button", { name: PAY_NAME });
/** Pay's state under any label (busy, it reads differently). */
const payState = () => screen.getByTestId(`${payTestId(ACCEPTED)}-pay`).props.accessibilityState;
const failure = () => screen.queryByTestId(`${payTestId(ACCEPTED)}-failure`);
/** Reads the wallet again: only the notice that says the cards could not be loaded offers it. */
const retry = (name = "Try again") => within(failure()!).getByRole("button", { name });
const cardsNotLoaded = () => new ApiError(502, "stripe_error");
/** What a screen reader heard of a notice with this title, each time it was announced. */
const heard = (title: string) =>
  jest
    .mocked(AccessibilityInfo.announceForAccessibilityWithOptions)
    .mock.calls.map(([message]) => message)
    .filter((message) => message.startsWith(title));
/** The total as the API priced the payment: on the card only once the API was asked for it. */
const total = () => screen.queryByTestId(`${payTestId(ACCEPTED)}-total`);
const said = () => jest.mocked(AccessibilityInfo.announceForAccessibility).mock.calls.flat();
const sheetFailed = (code: PaymentSheetError, message: string): Presented => ({
  error: { code, message },
});

/** What each of Stripe's sheets was set up for, in the order they were. */
const opened = () =>
  jest.mocked(initPaymentSheet).mock.calls.map(([params]) => {
    if (params.setupIntentClientSecret) return "card";
    return params.paymentIntentClientSecret ? "payment" : "neither";
  });

/** The card's sheet as Stripe ends it once the card is saved: the wallet lists it from then on. */
const savesTheCard = (): Promise<Presented> => {
  api.wallet = () => Promise.resolve([NEW]);
  return Promise.resolve({});
};

beforeEach(() => {
  freezeClock();
  navigation.reset();
  resetPayments();
  session.generation = 1; // a failed test may leave a later session behind
  api.quotes = () => Promise.resolve(list([ACCEPTED, OTHER]));
  api.job = () => Promise.reject(new ApiError(404, "not_found"));
  api.accept = () => Promise.resolve(ACCEPTED);
  api.payment = () => Promise.resolve(SHEET);
  resetWalletApi();
  api.wallet = () => Promise.resolve([]); // this suite's customer: no card saved
  routeApi();
  jest.mocked(initStripe).mockReset().mockResolvedValue(undefined);
  jest.mocked(initPaymentSheet).mockReset().mockResolvedValue({});
  jest.mocked(presentPaymentSheet).mockReset().mockResolvedValue({});
  jest.mocked(resetPaymentSheetCustomer).mockReset().mockResolvedValue(null);
  jest.mocked(AccessibilityInfo.announceForAccessibility).mockClear();
  jest.mocked(AccessibilityInfo.announceForAccessibilityWithOptions).mockClear();
});

afterEach(async () => {
  dismissToast();
  jest.useRealTimers();
  await act(() => i18n.changeLanguage("en"));
});

/** Opens the screen with the accepted quote and waits for Pay (no job yet). */
async function openUnpaid(client = newQueryClient()) {
  const view = await renderWithQuery(<App />, client);
  await screen.findByRole("button", { name: PAY_NAME });
  return { ...view, client };
}

const pressPay = () => act(async () => fireEvent.press(payButton()));
const pressRetry = () => act(async () => fireEvent.press(retry()));

/** The payment gave the app's one sheet back: the next flow can take it. */
const sheetIsFree = () =>
  waitFor(() => {
    const release = claimSheet();
    expect(release).not.toBeNull();
    release?.();
  });

describe("a customer with no saved card adds one first (#565)", () => {
  it("Pay opens the wallet's Add a card, then the payment's sheet with the card listed", async () => {
    const cardSheet = deferred<Presented>();
    jest.mocked(presentPaymentSheet).mockReturnValueOnce(cardSheet.promise);
    const { client } = await openUnpaid();
    await pressPay();
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));

    // The card's sheet as the wallet opens it: the SetupIntent alone, no customer, no payment.
    expect(callsTo(apiGet, WALLET_PATH)).toEqual([[WALLET_PATH, { auth: true, generation: 1 }]]);
    expect(callsTo(apiPost, SETUP_PATH)).toEqual([
      [SETUP_PATH, undefined, { auth: true, generation: 1 }],
    ]);
    expect(opened()).toEqual(["card"]);
    const cardParams = jest.mocked(initPaymentSheet).mock.calls[0][0];
    expect(cardParams.setupIntentClientSecret).toBe(SETUP.client_secret);
    expect(cardParams).not.toHaveProperty("customerId");
    expect(cardParams).not.toHaveProperty("customerSessionClientSecret");
    expect(said()).toEqual([CARD_FIRST]);
    // No payment yet: the API is asked for it, and creates it, only once the card is saved.
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(total()).toBeNull();
    // While it is up: one change of the wallet, the app's one sheet, and a second tap ignored.
    expect(client.isMutating(WALLET_CHANGE)).toBe(1);
    expect(claimSheet()).toBeNull();
    await act(async () => fireEvent.press(screen.getByTestId(`${payTestId(ACCEPTED)}-pay`)));
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(callsTo(apiPost, SETUP_PATH)).toHaveLength(1);

    // Stripe saves the card: listed, made the default (the first card's rule), and said. The
    // payment is asked for now, once.
    const answer = deferred<PaymentSheetOut>();
    api.payment = () => answer.promise;
    api.wallet = () => Promise.resolve([NEW]);
    await act(async () => cardSheet.resolve({}));
    await waitFor(() => expect(toast()).toEqual({ message: "Card saved.", tone: "success" }));
    expect(callsTo(apiPost, PAYMENT_PATH)).toEqual([
      [
        PAYMENT_PATH,
        undefined,
        { auth: true, generation: 1, params: { request_id: REQUEST_ID, quote_id: ACCEPTED.id } },
      ],
    ]);
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(2);
    expect(callsTo(apiPost, DEFAULT_PATH)).toEqual([
      [
        DEFAULT_PATH,
        undefined,
        { auth: true, generation: 1, params: { payment_method_id: NEW.id } },
      ],
    ]);
    expect(cachedWallet(client)).toEqual([`${NEW.id}*`]);
    // Between the two sheets the payment keeps the app's one sheet, and Pay stays busy.
    expect(claimSheet()).toBeNull();
    expect(payState()).toMatchObject({ busy: true });
    expect(presentPaymentSheet).toHaveBeenCalledTimes(1);
    expect(client.isMutating(WALLET_CHANGE)).toBe(0);

    // The API's answer comes, and the payment's sheet opens with the customer: it lists the card.
    await act(async () => answer.resolve(SHEET));
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(2));
    expect(opened()).toEqual(["card", "payment"]);
    expect(paymentStore.getState().summaries[ACCEPTED.id]).toMatchObject({
      customer_total_cents: SHEET.customer_total_cents,
    });
    expect(jest.mocked(initPaymentSheet).mock.calls[1][0]).toMatchObject({
      customerId: SHEET.customer_id,
      customerSessionClientSecret: SHEET.customer_session_client_secret,
      paymentIntentClientSecret: SHEET.payment_intent_client_secret,
    });
    expect(said()).toEqual([CARD_FIRST, TOTAL]);
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(callsTo(apiPost, SETUP_PATH)).toHaveLength(1);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    await sheetIsFree();
  });

  it("asks for the payment while the wallet applies its rule, and opens it once the rule is applied", async () => {
    const rule = deferred<typeof NEW>();
    api.makeDefault = () => rule.promise;
    jest.mocked(presentPaymentSheet).mockImplementationOnce(savesTheCard);
    await openUnpaid();
    await pressPay();
    await waitFor(() => expect(callsTo(apiPost, DEFAULT_PATH)).toHaveLength(1));

    // Asked for already, and answered: the payment's sheet still waits for the wallet.
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    await act(async () => undefined);
    expect(opened()).toEqual(["card"]);
    expect(toast()).toBeNull();
    expect(payState()).toMatchObject({ busy: true });

    await act(async () => rule.resolve({ ...NEW, is_default: true }));
    await waitFor(() => expect(opened()).toEqual(["card", "payment"]));
    expect(toast()).toEqual({ message: "Card saved.", tone: "success" });
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
  });

  it("a quote accepted a moment ago goes the same way: the card first, then the payment", async () => {
    api.quotes = () => Promise.resolve(list([QUOTE, OTHER]));
    jest.mocked(presentPaymentSheet).mockImplementationOnce(savesTheCard);
    await renderWithQuery(<App />);
    await fireEvent.press(
      await screen.findByRole("button", { name: "Accept the quote from María P. for $180.50" }),
    );
    api.quotes = () => Promise.resolve(list([ACCEPTED, OTHER]));
    await fireEvent.press(screen.getByTestId("accept-quote-confirm"));

    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(opened()).toEqual(["card", "payment"]);
    expect(said()).toEqual(expect.arrayContaining([CARD_FIRST, TOTAL]));
    expect(callsTo(apiPost, ACCEPT_PATH)).toHaveLength(1);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
  });

  it("closing the card's sheet creates no payment, charges nothing, saves nothing and leaves Pay as it was", async () => {
    jest.mocked(presentPaymentSheet).mockResolvedValueOnce(CANCELED);
    const { client } = await openUnpaid();
    await pressPay();
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(payState()).toMatchObject({ busy: false }));
    await act(async () => undefined);

    // Nothing was created: the API was never asked for the payment (that call creates it and its
    // PaymentIntent), no quote was accepted, and the payment's sheet never opened.
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(callsTo(apiPost, ACCEPT_PATH)).toHaveLength(0);
    expect(opened()).toEqual(["card"]);
    expect(presentPaymentSheet).toHaveBeenCalledTimes(1);
    // All the attempt sent: the wallet's read and the card form's SetupIntent.
    expect(jest.mocked(apiPost).mock.calls.map(([path]) => path)).toEqual([SETUP_PATH]);
    expect(paymentStore.getState().summaries).toEqual({});
    expect(total()).toBeNull();
    // Nothing saved: no card listed again, no default asked for.
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1);
    expect(callsTo(apiPost, DEFAULT_PATH)).toHaveLength(0);
    expect(cachedWallet(client)).toEqual([]);
    expect(client.isMutating()).toBe(0);
    // The screen where it was: Pay, no notice, no toast, nothing confirming.
    expect(payButton()).toBeEnabled();
    expect(failure()).toBeNull();
    expect(toast()).toBeNull();
    expect(screen.queryByText(CONFIRMING)).toBeNull();
    expect(paymentStore.getState().confirming).toEqual({});

    // Pay again: the wallet, listed empty, is asked again, and the card's sheet comes back. The
    // payment is asked for once, after this card is saved.
    jest.mocked(presentPaymentSheet).mockImplementationOnce(savesTheCard);
    await pressPay();
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(opened()).toEqual(["card", "card", "payment"]);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
  });

  it("a card form closed while the payment could not be made anyway asks nothing of the payment", async () => {
    // It would say so if it were asked.
    api.payment = () => Promise.reject(new ApiError(409, "payment_needs_review"));
    jest.mocked(presentPaymentSheet).mockResolvedValueOnce(CANCELED);
    await openUnpaid();
    await pressPay();
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(payState()).toMatchObject({ busy: false }));
    await act(async () => undefined);

    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(failure()).toBeNull();
    expect(toast()).toBeNull();
    await sheetIsFree();
  });

  it.each([
    [
      "the API cannot prepare the card (503)",
      () => (api.setup = () => Promise.reject(new ApiError(503, "not_configured"))),
      "We couldn't open the card form",
      "No charge was made. Please try again in a moment.",
    ],
    [
      "too many cards asked for (429)",
      () => (api.setup = () => Promise.reject(new ApiError(429, "rate_limited"))),
      "We couldn't open the card form",
      "No charge was made. Please try again in a moment.",
    ],
    [
      "any other refusal of the card (502)",
      () => (api.setup = () => Promise.reject(new ApiError(502, "stripe_error"))),
      "We couldn't open the card form",
      "No charge was made. Please try again in a moment.",
    ],
    [
      "no connection when the card is asked for",
      () => (api.setup = () => Promise.reject(new NetworkError(false))),
      "No connection",
      "Check your internet and try again.",
    ],
    [
      "the card's sheet that cannot be set up",
      () =>
        jest.mocked(initPaymentSheet).mockResolvedValueOnce({
          error: { code: PaymentSheetError.Failed, message: "No such seti_123" },
        }),
      "We couldn't open the card form",
      "No charge was made. Please try again in a moment.",
    ],
    [
      "a card Stripe could not save",
      () =>
        jest
          .mocked(presentPaymentSheet)
          .mockResolvedValueOnce(
            sheetFailed(PaymentSheetError.Failed, "Your card 4000 0000 0000 9995 was declined"),
          ),
      "Your card wasn't saved",
      "No charge was made. Try again, or use another card.",
    ],
    [
      "the card's sheet timing out",
      () =>
        jest
          .mocked(presentPaymentSheet)
          .mockResolvedValueOnce(sheetFailed(PaymentSheetError.Timeout, "Timed out for jane@x.io")),
      "Saving your card took too long",
      "No charge was made. Please try again.",
    ],
  ])("%s: says so, charges nothing, and Pay stays", async (_, arrange, title, body) => {
    arrange();
    await openUnpaid();
    await pressPay();

    const notice = await screen.findByTestId(`${payTestId(ACCEPTED)}-failure`);
    expect(within(notice).getByText(title)).toBeTruthy();
    expect(within(notice).getByText(body)).toBeTruthy();
    expect(notice.props.accessibilityRole).toBe("alert");
    expect(within(notice).queryByRole("button")).toBeNull(); // Pay is the way on
    expect(screen.queryByText(/4000|jane@|seti_/)).toBeNull();
    // No payment, no sheet for one, and nothing confirming: the card came first and did not
    // get in.
    expect(opened()).not.toContain("payment");
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(paymentStore.getState().confirming).toEqual({});
    expect(payButton()).toBeEnabled();
    expect(payState()).toMatchObject({ busy: false });

    // Pay again, with the card going in this time: the notice clears and the payment goes on.
    api.setup = () => Promise.resolve(SETUP);
    jest.mocked(presentPaymentSheet).mockImplementationOnce(savesTheCard);
    await pressPay();
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(failure()).toBeNull();
    expect(opened().slice(-2)).toEqual(["card", "payment"]);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
  });

  it("a sheet that timed out after Stripe saved the card: the next Pay goes to the payment", async () => {
    jest.mocked(presentPaymentSheet).mockImplementationOnce(() => {
      api.wallet = () => Promise.resolve([NEW]);
      return Promise.resolve(sheetFailed(PaymentSheetError.Timeout, "timeout"));
    });
    const { client } = await openUnpaid();
    await pressPay();
    expect(await screen.findByText("Saving your card took too long")).toBeTruthy();
    // Listed again all the same, and given the first card's rule. No payment for a sheet that
    // did not say the card was saved.
    expect(cachedWallet(client)).toEqual([`${NEW.id}*`]);
    expect(callsTo(apiPost, DEFAULT_PATH)).toHaveLength(1);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);

    await pressPay();
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(opened()).toEqual(["card", "payment"]);
    expect(callsTo(apiPost, SETUP_PATH)).toHaveLength(1);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(2); // the first Pay's two; none since
  });

  it("a card saved without its default still pays: the wallet's own words say so", async () => {
    api.makeDefault = () => Promise.reject(new ApiError(502, "stripe_error"));
    jest.mocked(presentPaymentSheet).mockImplementationOnce(savesTheCard);
    const { client } = await openUnpaid();
    await pressPay();

    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(toast()).toEqual({
      message: "Card saved. We couldn't make it your default: open the card to try again.",
      tone: "neutral",
    });
    expect(cachedWallet(client)).toEqual([NEW.id]);
    expect(opened()).toEqual(["card", "payment"]);
  });

  it("after the card, a quote that can no longer be paid opens no payment: said once the wallet is done, and the card stays", async () => {
    const rule = deferred<typeof NEW>();
    api.makeDefault = () => rule.promise;
    jest.mocked(presentPaymentSheet).mockImplementationOnce(() => {
      api.payment = () => Promise.reject(new ApiError(409, "payment_not_available"));
      return savesTheCard();
    });
    const { client } = await openUnpaid();
    await pressPay();
    await waitFor(() => expect(callsTo(apiPost, DEFAULT_PATH)).toHaveLength(1));
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    await act(async () => undefined);
    // The refusal waits for the wallet: "Card saved" is not said over it.
    expect(toast()).toBeNull();
    expect(payState()).toMatchObject({ busy: true });

    await act(async () => rule.resolve({ ...NEW, is_default: true }));
    await waitFor(() => expect(payState()).toMatchObject({ busy: false }));

    expect(opened()).toEqual(["card"]);
    expect(toast()).toEqual({
      message: "This quote can't be paid right now. Your quotes are up to date.",
      tone: "danger",
    });
    expect(cachedWallet(client)).toEqual([`${NEW.id}*`]);
    expect(paymentStore.getState().confirming).toEqual({});
  });

  it("a payment the API refuses is learned once the card is saved: it says why, and the card stays", async () => {
    api.payment = () => Promise.reject(new ApiError(409, "pro_not_hireable"));
    jest.mocked(presentPaymentSheet).mockImplementationOnce(savesTheCard);
    const { client } = await openUnpaid();
    await pressPay();

    expect(await screen.findByText("This pro can't take payments right now")).toBeTruthy();
    // Asked once, after the card: the card form came first, and no payment's sheet followed.
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    expect(opened()).toEqual(["card"]);
    expect(toast()).toEqual({ message: "Card saved.", tone: "success" });
    expect(cachedWallet(client)).toEqual([`${NEW.id}*`]);
    expect(paymentStore.getState().confirming).toEqual({});
    expect(payButton()).toBeEnabled();

    // Pay again, the pro hireable by now: the saved card pays, and no card form comes back.
    api.payment = () => Promise.resolve(SHEET);
    await pressPay();
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(opened()).toEqual(["card", "payment"]);
    expect(callsTo(apiPost, SETUP_PATH)).toHaveLength(1);
  });

  it("does not start while another change of the wallet is unanswered", async () => {
    const client = newQueryClient();
    const other = deferred<null>();
    const change = client
      .getMutationCache()
      .build(client, { ...WALLET_CHANGE, mutationFn: () => other.promise });
    void change.execute(undefined);
    await openUnpaid(client);
    await pressPay();

    expect(await screen.findByText("We couldn't open the card form")).toBeTruthy();
    expect(callsTo(apiPost, SETUP_PATH)).toHaveLength(0);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(initPaymentSheet).not.toHaveBeenCalled();
    expect(payButton()).toBeEnabled();
    await act(async () => other.resolve(null));
  });

  it.each([
    [
      "the saved cards could not be listed",
      () => (api.wallet = () => Promise.reject(new ApiError(502, "stripe_error"))),
      "No pudimos cargar tus tarjetas",
      "No se hizo ningún cargo. Inténtalo de nuevo.",
      [],
    ],
    [
      "the card form could not open",
      () => (api.setup = () => Promise.reject(new ApiError(503, "not_configured"))),
      "No pudimos abrir el formulario de la tarjeta",
      "No se hizo ningún cargo. Inténtalo de nuevo en un momento.",
      [],
    ],
    [
      "the card was not saved",
      () =>
        jest
          .mocked(presentPaymentSheet)
          .mockResolvedValueOnce(sheetFailed(PaymentSheetError.Failed, "declined")),
      "Tu tarjeta no se guardó",
      "No se hizo ningún cargo. Inténtalo de nuevo o usa otra tarjeta.",
      ["Primero, agrega una tarjeta. Después confirmarás el pago."],
    ],
    [
      "saving the card took too long",
      () =>
        jest
          .mocked(presentPaymentSheet)
          .mockResolvedValueOnce(sheetFailed(PaymentSheetError.Timeout, "timeout")),
      "Guardar tu tarjeta tardó demasiado",
      "No se hizo ningún cargo. Inténtalo de nuevo.",
      ["Primero, agrega una tarjeta. Después confirmarás el pago."],
    ],
  ])("speaks Spanish when %s", async (_, arrange, title, body, announced) => {
    await act(() => i18n.changeLanguage("es"));
    arrange();
    await renderWithQuery(<App />);
    const pay = await screen.findByRole("button", {
      name: /^Pagar 180,50\sUS\$ por el presupuesto de María P\.$/,
    });
    await act(async () => fireEvent.press(pay));

    const notice = await screen.findByTestId(`${payTestId(ACCEPTED)}-failure`);
    expect(within(notice).getByText(title)).toBeTruthy();
    expect(within(notice).getByText(body)).toBeTruthy();
    expect(said()).toEqual(announced);
  });
});

describe("a wallet that could not be read (#565, #874)", () => {
  it.each([
    ["a refusal (502)", cardsNotLoaded],
    ["a server error (500)", () => new ApiError(500, "internal_error")],
    ["payments not set up (503)", () => new ApiError(503, "not_configured")],
    ["too many reads (429)", () => new ApiError(429, "rate_limited")],
    ["an answer that is no answer", () => new TypeError("Unexpected token <")],
  ])("%s opens no sheet at all, says so, and Pay stays", async (_, error) => {
    api.wallet = () => Promise.reject(error());
    const { client } = await openUnpaid();
    await pressPay();

    const notice = await screen.findByTestId(`${payTestId(ACCEPTED)}-failure`);
    expect(within(notice).getByText(CARDS_NOT_LOADED)).toBeTruthy();
    expect(within(notice).getByText(NO_CHARGE)).toBeTruthy();
    expect(notice.props.accessibilityRole).toBe("alert");
    expect(heard(CARDS_NOT_LOADED)).toEqual([`${CARDS_NOT_LOADED}. ${NO_CHARGE}`]);
    expect(retry()).toBeEnabled();
    // Neither sheet: the payment's without the step would take a card it cannot keep. And no
    // payment: whether a card comes first is not known.
    expect(initStripe).not.toHaveBeenCalled();
    expect(initPaymentSheet).not.toHaveBeenCalled();
    expect(jest.mocked(apiPost).mock.calls).toEqual([]);
    expect(client.getQueryData(PAYMENT_METHODS_QUERY_KEY)).toBeUndefined();
    expect(payButton()).toBeEnabled();
    expect(said()).toEqual([]);

    // Pay again once the wallet answers: a saved card pays as ever.
    api.wallet = () => Promise.resolve([VISA]);
    await pressPay();
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(opened()).toEqual(["payment"]);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
  });

  it("no connection for the wallet alone says no connection", async () => {
    api.wallet = () => Promise.reject(new NetworkError(false));
    await openUnpaid();
    await pressPay();

    const notice = await screen.findByTestId(`${payTestId(ACCEPTED)}-failure`);
    expect(within(notice).getByText("No connection")).toBeTruthy();
    expect(within(notice).getByText("Check your internet and try again.")).toBeTruthy();
    expect(within(notice).queryByRole("button")).toBeNull(); // as before #874: Pay is the way on
    expect(initPaymentSheet).not.toHaveBeenCalled();
    expect(jest.mocked(apiPost).mock.calls).toEqual([]);
  });

  it("Try again reads the wallet again: with a saved card, the payment goes on", async () => {
    api.wallet = () => Promise.reject(cardsNotLoaded());
    const { client } = await openUnpaid();
    await pressPay();
    await waitFor(() => expect(failure()).not.toBeNull());

    api.wallet = () => Promise.resolve([VISA]);
    jest.mocked(presentPaymentSheet).mockResolvedValueOnce(CANCELED);
    await pressRetry();
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(payState()).toMatchObject({ busy: false }));

    expect(failure()).toBeNull();
    expect(opened()).toEqual(["payment"]);
    expect(callsTo(apiGet, WALLET_PATH)).toEqual([
      [WALLET_PATH, { auth: true, generation: 1 }],
      [WALLET_PATH, { auth: true, generation: 1 }],
    ]);
    expect(callsTo(apiPost, SETUP_PATH)).toHaveLength(0);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    expect(cachedWallet(client)).toEqual([`${VISA.id}*`]);

    // The wallet is known from here on: the next Pay reads nothing.
    await pressPay();
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(2);
  });

  it("Try again with no card saved: the card first, then the payment", async () => {
    api.wallet = () => Promise.reject(cardsNotLoaded());
    await openUnpaid();
    await pressPay();
    await waitFor(() => expect(failure()).not.toBeNull());

    const cardSheet = deferred<Presented>();
    api.wallet = () => Promise.resolve([]);
    jest.mocked(presentPaymentSheet).mockReturnValueOnce(cardSheet.promise);
    await pressRetry();
    await waitFor(() => expect(opened()).toEqual(["card"]));
    expect(failure()).toBeNull();
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);

    api.wallet = () => Promise.resolve([NEW]);
    await act(async () => cardSheet.resolve({}));
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(opened()).toEqual(["card", "payment"]);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
  });

  it("Try again that fails again says the same, once more, and asks nothing by itself", async () => {
    api.wallet = () => Promise.reject(cardsNotLoaded());
    await openUnpaid();
    await pressPay();
    await waitFor(() => expect(failure()).not.toBeNull());

    const again = deferred<Wallet>();
    api.wallet = () => again.promise;
    await pressRetry();
    await waitFor(() => expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(2));
    // While it reads: the notice is gone, Pay is busy, and a tap on it reads nothing more.
    expect(failure()).toBeNull();
    expect(payState()).toMatchObject({ busy: true });
    await act(async () => fireEvent.press(screen.getByTestId(`${payTestId(ACCEPTED)}-pay`)));
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(2);

    await act(async () => again.reject(cardsNotLoaded()));
    await waitFor(() => expect(failure()).not.toBeNull());
    expect(within(failure()!).getByText(CARDS_NOT_LOADED)).toBeTruthy();
    expect(within(failure()!).getByText(NO_CHARGE)).toBeTruthy();
    expect(retry()).toBeEnabled();
    expect(heard(CARDS_NOT_LOADED)).toHaveLength(2);
    await act(async () => undefined);
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(2);
    expect(jest.mocked(apiPost).mock.calls).toEqual([]);
    expect(initPaymentSheet).not.toHaveBeenCalled();
    await sheetIsFree();
  });

  it("two presses in one frame read the wallet once", async () => {
    const wallet = deferred<Wallet>();
    api.wallet = () => wallet.promise;
    const client = newQueryClient();
    const { result } = await renderHook(() => usePayQuote(REQUEST_ID, ACCEPTED.id), {
      wrapper: ({ children }: PropsWithChildren) =>
        createElement(QueryClientProvider, { client }, children),
    });
    await act(async () => {
      void result.current.pay();
      void result.current.pay();
    });
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1);

    await act(async () => wallet.reject(cardsNotLoaded()));
    await waitFor(() => expect(result.current).toMatchObject({ failure: "walletUnknown" }));
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1);
    expect(jest.mocked(apiPost).mock.calls).toEqual([]);
  });

  it("speaks Spanish, Try again included", async () => {
    await act(() => i18n.changeLanguage("es"));
    api.wallet = () => Promise.reject(cardsNotLoaded());
    await renderWithQuery(<App />);
    await screen.findByRole("button", { name: /^Pagar / });
    await act(async () => fireEvent.press(screen.getByTestId(`${payTestId(ACCEPTED)}-pay`)));
    await waitFor(() => expect(failure()).not.toBeNull());

    const title = "No pudimos cargar tus tarjetas";
    const body = "No se hizo ningún cargo. Inténtalo de nuevo.";
    expect(within(failure()!).getByText(title)).toBeTruthy();
    expect(within(failure()!).getByText(body)).toBeTruthy();
    expect(heard(title)).toEqual([`${title}. ${body}`]);
    expect(retry("Intentar de nuevo")).toBeEnabled();
  });

  it.each<[string, () => unknown]>([
    ["a refusal (502)", cardsNotLoaded],
    ["no connection", () => new NetworkError(false)],
    ["an expired session", () => new SessionExpiredError()],
  ])("%s that answers a session gone meanwhile says nothing", async (_, error) => {
    const wallet = deferred<Wallet>();
    api.wallet = () => wallet.promise;
    await openUnpaid();
    await pressPay();
    await waitFor(() => expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1));

    // The session ends while the wallet is read, with this screen still up.
    session.generation += 1;
    await act(async () => wallet.reject(error()));
    await sheetIsFree();

    expect(failure()).toBeNull();
    expect(heard(CARDS_NOT_LOADED)).toEqual([]);
    expect(jest.mocked(apiPost).mock.calls).toEqual([]);
    session.generation = 1;
  });

  it("a session that expired on the wallet's read says nothing and opens nothing", async () => {
    api.wallet = () => Promise.reject(new SessionExpiredError());
    await openUnpaid();
    await pressPay();
    await waitFor(() => expect(payState()).toMatchObject({ busy: false }));

    expect(failure()).toBeNull();
    expect(initPaymentSheet).not.toHaveBeenCalled();
    expect(jest.mocked(apiPost).mock.calls).toEqual([]);
  });

  it("while it is still being read, nothing is asked of the payment and no sheet opens", async () => {
    const wallet = deferred<Wallet>();
    api.wallet = () => wallet.promise;
    jest.mocked(presentPaymentSheet).mockResolvedValueOnce(CANCELED);
    await openUnpaid();
    await pressPay();
    await waitFor(() => expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1));
    await act(async () => undefined);

    // Pay waits for the wallet alone: no payment before it is known whether a card comes first.
    expect(jest.mocked(apiPost).mock.calls).toEqual([]);
    expect(initStripe).not.toHaveBeenCalled();
    expect(initPaymentSheet).not.toHaveBeenCalled();
    expect(payState()).toMatchObject({ busy: true });

    await act(async () => wallet.resolve([]));
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));
    expect(opened()).toEqual(["card"]);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
  });
});

describe("'No charge was made' is true wherever the cards could not be loaded (#874)", () => {
  /** The notice, and what it says under its title. */
  const says = async () => {
    await waitFor(() => expect(screen.getByText(CARDS_NOT_LOADED)).toBeTruthy());
    return within(failure()!).queryByText(NO_CHARGE) ? "no charge" : "try again";
  };
  const walletFails = () => {
    api.wallet = () => Promise.reject(cardsNotLoaded());
  };

  it.each<[string, () => Promise<void>]>([
    [
      "the first Pay",
      async () => {
        walletFails();
        await openUnpaid();
        await pressPay();
      },
    ],
    [
      "a quote accepted a moment ago",
      async () => {
        walletFails();
        api.quotes = () => Promise.resolve(list([QUOTE, OTHER]));
        await renderWithQuery(<App />);
        await fireEvent.press(
          await screen.findByRole("button", { name: "Accept the quote from María P. for $180.50" }),
        );
        api.quotes = () => Promise.resolve(list([ACCEPTED, OTHER]));
        await fireEvent.press(screen.getByTestId("accept-quote-confirm"));
      },
    ],
    [
      "Pay with no connection before",
      async () => {
        api.wallet = () => Promise.reject(new NetworkError(false));
        await openUnpaid();
        await pressPay();
        await screen.findByText("No connection");
        walletFails();
        await pressPay();
      },
    ],
    [
      "Try again",
      async () => {
        walletFails();
        await openUnpaid();
        await pressPay();
        await says();
        await pressRetry();
        await waitFor(() => expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(2));
      },
    ],
    [
      "Pay after the card form was closed",
      async () => {
        jest.mocked(presentPaymentSheet).mockResolvedValueOnce(CANCELED);
        await openUnpaid();
        await pressPay();
        await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));
        await waitFor(() => expect(payState()).toMatchObject({ busy: false }));
        walletFails();
        await pressPay();
      },
    ],
    [
      "Pay after a card that was not saved",
      async () => {
        jest
          .mocked(presentPaymentSheet)
          .mockResolvedValueOnce(sheetFailed(PaymentSheetError.Failed, "declined"));
        await openUnpaid();
        await pressPay();
        await screen.findByText("Your card wasn't saved");
        walletFails();
        await pressPay();
      },
    ],
  ])("%s: said with no payment ever asked for", async (_, arrive) => {
    await arrive();

    expect(await says()).toBe("no charge");
    // The API creates the payment when it is asked for its sheet: never, on any of these ways.
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(opened()).not.toContain("payment");
    expect(retry()).toBeEnabled();
  });

  /** The quote may be paid and booked already, and only the look at the job would have said so. */
  it.each([
    ["refused (503)", () => new ApiError(503, "unavailable")],
    ["with too many tries (429)", () => new ApiError(429, "rate_limited")],
    ["with no connection", () => new NetworkError(false)],
  ])("not said while the look at the job failed, %s", async (_, error) => {
    walletFails();
    api.job = () => Promise.reject(error());
    const { client } = await openUnpaid();
    await pressPay();
    expect(await says()).toBe("try again");
    expect(heard(CARDS_NOT_LOADED)).toEqual([`${CARDS_NOT_LOADED}. Please try again.`]);
    expect(screen.queryByText(/No charge/)).toBeNull();
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);

    // The API answers that nothing is booked: now it is known.
    api.job = () => Promise.reject(new ApiError(404, "not_found"));
    await act(() => client.refetchQueries({ queryKey: jobQueryKey(REQUEST_ID) }));
    expect(await screen.findByText(NO_CHARGE)).toBeTruthy();
  });

  it("not said when the job was not there before, and the last look at it failed", async () => {
    walletFails();
    const { client } = await openUnpaid();
    api.job = () => Promise.reject(new ApiError(503, "unavailable"));
    await act(() => client.refetchQueries({ queryKey: jobQueryKey(REQUEST_ID) }));
    await pressPay();
    expect(await screen.findByText("Please try again.")).toBeTruthy();
    expect(screen.queryByText(/No charge/)).toBeNull();
  });

  it("not said once a payment's sheet has opened: one that timed out may have charged", async () => {
    // The first card goes in, but the wallet cannot be listed after it: it stays cached as empty.
    jest
      .mocked(presentPaymentSheet)
      .mockImplementationOnce(() => {
        walletFails();
        return Promise.resolve({});
      })
      .mockResolvedValueOnce(sheetFailed(PaymentSheetError.Timeout, "timeout"));
    const { client } = await openUnpaid();
    await pressPay();
    expect(await screen.findByText("The payment took too long")).toBeTruthy();
    expect(opened()).toEqual(["card", "payment"]);
    expect(cachedWallet(client)).toEqual([]);

    await pressPay();
    expect(await says()).toBe("try again");
    expect(within(failure()!).getByText("Please try again.")).toBeTruthy();
    expect(screen.queryByText(/No charge/)).toBeNull();
    expect(heard(CARDS_NOT_LOADED)).toEqual([`${CARDS_NOT_LOADED}. Please try again.`]);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1); // the first attempt's

    // The way on is the same: the card saved then is listed now, and pays.
    api.wallet = () => Promise.resolve([NEW]);
    await pressRetry();
    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(opened()).toEqual(["card", "payment", "payment"]);
  });
});

describe("a customer with a saved card pays as before (#565)", () => {
  it("a wallet already listed with a card asks nothing: no other call than the payment's", async () => {
    // It would fail if it were asked.
    api.wallet = () => Promise.reject(new ApiError(502, "stripe_error"));
    const client = newQueryClient();
    client.setQueryData<Wallet>(PAYMENT_METHODS_QUERY_KEY, [VISA]);
    await openUnpaid(client);
    await pressPay();

    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(0);
    expect(callsTo(apiPost, SETUP_PATH)).toHaveLength(0);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    expect(jest.mocked(apiPost)).toHaveBeenCalledTimes(1);
    expect(heard(CARDS_NOT_LOADED)).toEqual([]);
    expect(opened()).toEqual(["payment"]);
    expect(said()).toEqual([TOTAL]);
    expect(toast()).toBeNull();
  });

  it("a wallet not listed yet is read first: the payment is asked for as soon as it lists a card, and one sheet opens", async () => {
    const wallet = deferred<Wallet>();
    const answer = deferred<PaymentSheetOut>();
    api.wallet = () => wallet.promise;
    api.payment = () => answer.promise;
    const { client } = await openUnpaid();
    await pressPay();

    // The wallet alone, until it answers; then the payment, in the same turn.
    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    await act(async () => wallet.resolve([VISA]));
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    expect(initPaymentSheet).not.toHaveBeenCalled();
    await act(async () => answer.resolve(SHEET));

    expect(await screen.findByText(CONFIRMING)).toBeTruthy();
    expect(opened()).toEqual(["payment"]);
    expect(callsTo(apiPost, SETUP_PATH)).toHaveLength(0);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(1);
    expect(said()).toEqual([TOTAL]);
    // Kept as the wallet's screen would keep it.
    expect(cachedWallet(client)).toEqual([`${VISA.id}*`]);
  });
});

describe("the first card and the session, the screen (#565)", () => {
  it.each<[string, Wallet]>([
    ["an empty wallet", []],
    ["a wallet with a card", [VISA]],
  ])(
    "a sign-out while the wallet is read (%s): no card, no payment, and nothing of it kept",
    async (_, listed) => {
      const wallet = deferred<Wallet>();
      api.wallet = () => wallet.promise;
      const { client } = await openUnpaid();
      await pressPay();
      await waitFor(() => expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1));

      await signOut(session, client);
      await act(async () => wallet.resolve(listed));
      await act(async () => undefined);

      expect(jest.mocked(apiPost).mock.calls).toEqual([]);
      expect(initPaymentSheet).not.toHaveBeenCalled();
      expect(client.getQueryData(PAYMENT_METHODS_QUERY_KEY)).toBeUndefined();
      await sheetIsFree();
      session.generation = 1;
    },
  );

  it("a card saved after a sign-out is the last session's: no list, no payment, no word", async () => {
    const cardSheet = deferred<Presented>();
    jest.mocked(presentPaymentSheet).mockReturnValueOnce(cardSheet.promise);
    const { client } = await openUnpaid();
    await pressPay();
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));

    await signOut(session, client);
    api.wallet = () => Promise.resolve([NEW]);
    await act(async () => cardSheet.resolve({}));
    await act(async () => undefined);

    expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1);
    expect(callsTo(apiPost, DEFAULT_PATH)).toHaveLength(0);
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(opened()).toEqual(["card"]);
    expect(toast()).toBeNull();
    expect(client.getQueryData(PAYMENT_METHODS_QUERY_KEY)).toBeUndefined();
    expect(paymentStore.getState().confirming).toEqual({});
    // The cache was cleared under the add: the payment still ends, and gives the sheet back.
    await sheetIsFree();
    session.generation = 1;
  });

  it("a card sheet that timed out for a session that ended meanwhile: nothing is said of it", async () => {
    const listed = deferred<Wallet>();
    jest.mocked(presentPaymentSheet).mockImplementationOnce(() => {
      api.wallet = () => listed.promise;
      return Promise.resolve(sheetFailed(PaymentSheetError.Timeout, "timeout"));
    });
    await openUnpaid();
    await pressPay();
    await waitFor(() => expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(2));

    // The session ends while the wallet is looked up again, with this screen still up.
    session.generation += 1;
    await act(async () => listed.resolve([NEW]));
    await act(async () => undefined);

    expect(failure()).toBeNull();
    expect(toast()).toBeNull();
    expect(callsTo(apiPost, DEFAULT_PATH)).toHaveLength(0);
    await sheetIsFree();
    session.generation = 1;
  });

  it("an empty wallet learned with another screen in front asks for no card; Pay does on the way back (#801)", async () => {
    const wallet = deferred<Wallet>();
    api.wallet = () => wallet.promise;
    const view = await openUnpaid();
    await pressPay();
    await waitFor(() => expect(callsTo(apiGet, WALLET_PATH)).toHaveLength(1));
    await act(async () => navigation.setFocused(false));

    await act(async () => wallet.resolve([]));
    await act(async () => undefined);

    // No card form over the other screen, none prepared, no payment, and the attempt is over.
    expect(jest.mocked(apiPost).mock.calls).toEqual([]);
    expect(initPaymentSheet).not.toHaveBeenCalled();
    expect(said()).toEqual([]);

    await act(async () => navigation.setFocused(true));
    jest.mocked(presentPaymentSheet).mockResolvedValueOnce(CANCELED);
    await pressPay();
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));
    expect(opened()).toEqual(["card"]);
    await view.unmount();
  });

  it("a card saved after the screen left still gets its rule, and no payment opens", async () => {
    const cardSheet = deferred<Presented>();
    jest.mocked(presentPaymentSheet).mockReturnValueOnce(cardSheet.promise);
    const view = await openUnpaid();
    await pressPay();
    await waitFor(() => expect(presentPaymentSheet).toHaveBeenCalledTimes(1));
    await view.unmount();

    api.wallet = () => Promise.resolve([NEW]);
    await act(async () => cardSheet.resolve({}));
    await waitFor(() => expect(callsTo(apiPost, DEFAULT_PATH)).toHaveLength(1));
    await act(async () => undefined);

    expect(cachedWallet(view.client)).toEqual([`${NEW.id}*`]);
    // No payment is asked for, for a screen that left.
    expect(callsTo(apiPost, PAYMENT_PATH)).toHaveLength(0);
    expect(presentPaymentSheet).toHaveBeenCalledTimes(1);
    expect(paymentStore.getState().confirming).toEqual({});
    await sheetIsFree();
  });
});

describe("secrets (#565)", () => {
  it("no log, toast or announcement carries a secret of the card's sheet or the payment's", async () => {
    const spies = LOG_METHODS.map((method) =>
      jest.spyOn(console, method).mockImplementation(() => undefined),
    );
    try {
      jest.mocked(presentPaymentSheet).mockImplementationOnce(savesTheCard);
      const { client } = await openUnpaid();
      await pressPay();
      await screen.findByText(CONFIRMING);

      const written = [
        ...spies.flatMap((spy) => spy.mock.calls).map((args) => JSON.stringify(args)),
        ...said(),
        JSON.stringify(toast()),
        JSON.stringify(client.getQueryData(PAYMENT_METHODS_QUERY_KEY)),
        JSON.stringify(
          client
            .getMutationCache()
            .getAll()
            .map((mutation) => mutation.state.data),
        ),
      ];
      for (const secret of [...SECRETS, ...SETUP_SECRETS]) {
        expect(written.filter((line) => line.includes(secret))).toEqual([]);
      }
    } finally {
      spies.forEach((spy) => spy.mockRestore());
    }
  });
});
