import i18n from "@/i18n";

import {
  initPaymentSheet,
  initStripe,
  PaymentSheetError,
  presentPaymentSheet,
  resetPaymentSheetCustomer,
} from "@stripe/stripe-react-native";
import { act, fireEvent, screen } from "@testing-library/react-native";
import { AccessibilityInfo, Alert, type AccessibilityValue } from "react-native";

import { ApiError, NetworkError } from "@/api";
import { dismissToast } from "@/components/ui/toast";

import { toast, VISA } from "../../payment-methods/__tests__/helpers";
import type { Wallet } from "../../payment-methods/cards";
import { freezeClock, navigation, renderWithQuery } from "../../quotes/__tests__/helpers";
import type { PayFailure } from "../usePayQuote";
import {
  ACCEPTED,
  api,
  App,
  list,
  OTHER,
  payTestId,
  resetPayments,
  resetWalletApi,
  routeApi,
  SHEET,
} from "./helpers";

jest.mock("@/api", () => ({
  ...jest.requireActual("../../../api/errors"),
  apiGet: jest.fn(),
  apiPost: jest.fn(),
  onSignOut: () => () => undefined,
  sessionGeneration: () => 1,
  isCurrentGeneration: (generation: number) => generation === 1,
}));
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

// The whole quote screen and a payment walked through it, as the payment suite does.
jest.setTimeout(30_000);

type Language = "en" | "es";

/**
 * Every notice of a payment that did not start (#908), written out and never read from the
 * catalog: a changed catalog cannot vouch for itself.
 */
const NOTICES: Record<PayFailure, Record<Language, [title: string, body: string]>> = {
  offline: {
    en: ["No connection", "Check your internet and try again."],
    es: ["Sin conexión", "Revisa tu internet y vuelve a intentarlo."],
  },
  notConfigured: {
    en: ["Payments aren't available yet", "Please try again later."],
    es: ["Los pagos aún no están disponibles", "Inténtalo más tarde."],
  },
  needsReview: {
    en: ["We're checking your payment", "Try again in a few minutes."],
    es: ["Estamos revisando tu pago", "Inténtalo de nuevo en unos minutos."],
  },
  proNotHireable: {
    en: ["This pro can't take payments right now", "Please try again later."],
    es: ["Este profesional no puede recibir pagos ahora", "Inténtalo más tarde."],
  },
  generic: {
    en: ["We couldn't start the payment", "Please try again."],
    es: ["No pudimos iniciar el pago", "Inténtalo de nuevo."],
  },
  sheetFailed: {
    en: ["Your payment didn't go through", "Try again, or use another card or payment method."],
    es: ["Tu pago no se completó", "Inténtalo de nuevo o usa otra tarjeta u otro método de pago."],
  },
  sheetTimeout: {
    en: ["The payment took too long", "Please try again."],
    es: ["El pago tardó demasiado", "Inténtalo de nuevo."],
  },
  sheetUnavailable: {
    en: ["We couldn't open the payment", "Please try again in a moment."],
    es: ["No pudimos abrir el pago", "Inténtalo de nuevo en un momento."],
  },
  walletUnknown: {
    en: ["We couldn't load your cards", "Please try again."],
    es: ["No pudimos cargar tus tarjetas", "Inténtalo de nuevo."],
  },
  cardUnavailable: {
    en: ["We couldn't open the card form", "Please try again in a moment."],
    es: ["No pudimos abrir el formulario de la tarjeta", "Inténtalo de nuevo en un momento."],
  },
  cardFailed: {
    en: ["Your card wasn't saved", "Try again, or use another card."],
    es: ["Tu tarjeta no se guardó", "Inténtalo de nuevo o usa otra tarjeta."],
  },
  cardTimeout: {
    en: ["Saving your card took too long", "Please try again."],
    es: ["Guardar tu tarjeta tardó demasiado", "Inténtalo de nuevo."],
  },
};
/** The one button a notice may hold: the cards that could not be loaded are asked for again. */
const RETRY: Record<Language, string> = { en: "Try again", es: "Intentar de nuevo" };

/** What is said as one of Stripe's sheets opens, before it fails. */
const OPENING = {
  card: {
    en: /^First, add a card\. You'll confirm the payment next\.$/,
    es: /^Primero, agrega una tarjeta\. Después confirmarás el pago\.$/,
  },
  payment: {
    en: /^Total \$180\.50\. Opening payment\.$/,
    es: /^Total 180,50\sUS\$\. Abriendo el pago\.$/,
  },
} as const;

/** Any word of money taken, not taken, given back or free. */
const CLAIM: Record<Language, RegExp> = {
  en: /charg|debit|\bbill(ed|ing)?\b|\bmoney\b|\bpaid\b|refund|deduct|withdr|\btaken\b|\bfree\b|\bnothing\b|comes next|didn't go through|\bcosts?\b/iu,
  es: /carg(?:o|os|ó|amos|aron|ado)(?!\p{L})|cobr|debit|dinero|pagad[oa]|pagaste|reembols|descont|gratis|\bnada\b|lo siguiente es el pago|no se complet|cuesta/iu,
};
/** Sentences about money on this screen that #903 still has to prove or change. */
const OPEN_CLAIMS =
  /Payment comes next|Lo siguiente es el pago|payment didn't go through|pago no se completó/;

const payWith = (cards: Wallet) => {
  api.wallet = () => Promise.resolve(cards);
};
const refuse = (error: unknown) => () => {
  payWith([VISA]);
  api.payment = () => Promise.reject(error);
};
/** Stripe's own message never shows, whatever it says. */
const sheetEnds = (cards: Wallet, code: PaymentSheetError) => () => {
  payWith(cards);
  jest.mocked(presentPaymentSheet).mockResolvedValueOnce({
    error: { code, message: "No charge was made. No se hizo ningún cargo." },
  });
};

/** How each failure is reached, and the sheet that opened before it, if any. */
const REACHED: Record<PayFailure, { arrange: () => void; opens?: keyof typeof OPENING }> = {
  offline: { arrange: refuse(new NetworkError(false)) },
  notConfigured: { arrange: refuse(new ApiError(503, "not_configured")) },
  needsReview: { arrange: refuse(new ApiError(409, "payment_needs_review")) },
  proNotHireable: { arrange: refuse(new ApiError(409, "pro_not_hireable")) },
  generic: { arrange: refuse(new ApiError(502, "payments_error")) },
  sheetFailed: { arrange: sheetEnds([VISA], PaymentSheetError.Failed), opens: "payment" },
  sheetTimeout: { arrange: sheetEnds([VISA], PaymentSheetError.Timeout), opens: "payment" },
  sheetUnavailable: {
    arrange: () => {
      payWith([VISA]);
      jest.mocked(initPaymentSheet).mockResolvedValueOnce({
        error: { code: PaymentSheetError.Failed, message: "No such payment" },
      });
    },
  },
  walletUnknown: {
    arrange: () => {
      api.wallet = () => Promise.reject(new ApiError(502, "stripe_error"));
    },
  },
  cardUnavailable: {
    arrange: () => {
      api.setup = () => Promise.reject(new ApiError(503, "not_configured"));
    },
  },
  cardFailed: { arrange: sheetEnds([], PaymentSheetError.Failed), opens: "card" },
  cardTimeout: { arrange: sheetEnds([], PaymentSheetError.Timeout), opens: "card" },
};
const CASES = (["en", "es"] as const).flatMap((language) =>
  (Object.keys(NOTICES) as PayFailure[]).map((failure) => [language, failure] as const),
);

type Drawn = { props?: Record<string, unknown>; children?: unknown } | string | null | undefined;
const SPOKEN_PROPS = [
  "accessibilityLabel",
  "accessibilityHint",
  "aria-label",
  "placeholder",
  "title",
];
/** Every text under a node, and every label, hint or value a screen reader takes from it. */
function words(node: unknown): string[] {
  if (Array.isArray(node)) return node.flatMap(words);
  const drawn = node as Drawn;
  if (typeof drawn === "string") return [drawn];
  if (!drawn) return [];
  const value = drawn.props?.accessibilityValue as AccessibilityValue | undefined;
  const spoken = [...SPOKEN_PROPS.map((name) => drawn.props?.[name]), value?.text];
  return [...spoken.filter((text) => typeof text === "string"), ...words(drawn.children)];
}
const unique = (texts: string[]) => [...new Set(texts)];

const queued = () =>
  jest
    .mocked(AccessibilityInfo.announceForAccessibilityWithOptions)
    .mock.calls.map(([message]) => message);
const said = () => jest.mocked(AccessibilityInfo.announceForAccessibility).mock.calls.flat();

beforeEach(() => {
  freezeClock();
  navigation.reset();
  resetPayments();
  api.quotes = () => Promise.resolve(list([ACCEPTED, OTHER]));
  api.job = () => Promise.reject(new ApiError(404, "not_found"));
  api.payment = () => Promise.resolve(SHEET);
  resetWalletApi();
  payWith([]);
  routeApi();
  jest.mocked(initStripe).mockReset().mockResolvedValue(undefined);
  jest.mocked(initPaymentSheet).mockReset().mockResolvedValue({});
  jest.mocked(presentPaymentSheet).mockReset().mockResolvedValue({});
  jest.mocked(resetPaymentSheetCustomer).mockReset().mockResolvedValue(null);
});

afterEach(async () => {
  dismissToast();
  jest.useRealTimers();
  await act(() => i18n.changeLanguage("en"));
});

describe("a payment that did not start, on the quote's screen (#908)", () => {
  it.each(CASES)(
    "%s, %s: draws and says its notice, and nothing of a charge",
    async (lang, why) => {
      const alert = jest.spyOn(Alert, "alert");
      await act(() => i18n.changeLanguage(lang));
      REACHED[why].arrange();
      await renderWithQuery(<App />);
      const pay = await screen.findByTestId(`${payTestId(ACCEPTED)}-pay`);
      jest.mocked(AccessibilityInfo.announceForAccessibilityWithOptions).mockClear();
      jest.mocked(AccessibilityInfo.announceForAccessibility).mockClear();
      await act(async () => fireEvent.press(pay));
      const notice = await screen.findByTestId(`${payTestId(ACCEPTED)}-failure`);
      await act(async () => undefined);

      // Drawn: its title, its body and at most Try again. Spoken: the same two, once.
      const [title, body] = NOTICES[why][lang];
      const button = why === "walletUnknown" ? [RETRY[lang]] : [];
      expect(unique(words(notice))).toEqual([title, body, ...button]);
      expect(queued()).toEqual([`${title}. ${body}`]);
      const { opens } = REACHED[why];
      expect(said()).toEqual(opens ? [expect.stringMatching(OPENING[opens][lang])] : []);

      // Around it: no other text, label, toast or dialog speaks of money taken or not.
      const around = [
        ...words(screen.toJSON()),
        toast()?.message ?? "",
        ...alert.mock.calls.flat(),
      ];
      const claims = unique(around.map(String)).filter((text) => CLAIM[lang].test(text));
      expect(claims.filter((text) => !OPEN_CLAIMS.test(text))).toEqual([]);
    },
  );

  it.each([
    ["en", "Nothing was taken from your card."],
    ["en", "You weren't charged."],
    ["es", "No se cargó nada a tu tarjeta."],
    ["es", "No se cobró nada."],
  ] as const)("%s knows %s for a word of a charge", (language, text) => {
    expect(text).toMatch(CLAIM[language]);
    expect(text).not.toMatch(OPEN_CLAIMS);
  });
});
