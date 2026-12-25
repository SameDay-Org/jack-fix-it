import i18n from "@/i18n";

import {
  initPaymentSheet,
  initStripe,
  PaymentSheetError,
  presentPaymentSheet,
  resetPaymentSheetCustomer,
} from "@stripe/stripe-react-native";
import { act, fireEvent, screen } from "@testing-library/react-native";
import {
  AccessibilityInfo,
  Alert,
  type AccessibilityActionInfo,
  type AccessibilityValue,
} from "react-native";

import { ApiError, NetworkError } from "@/api";
import { dismissToast } from "@/components/ui/toast";

import { toast, VISA } from "../../payment-methods/__tests__/helpers";
import type { Wallet } from "../../payment-methods/cards";
import { fakeClock, navigation, renderWithQuery } from "../../quotes/__tests__/helpers";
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
    en: ["We couldn't confirm your payment", "Please try again."],
    es: ["No pudimos confirmar tu pago", "Inténtalo de nuevo."],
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
/** What a notice draws: its title, its body and at most that button. */
const noticeTexts = (language: Language, failure: PayFailure): string[] => [
  ...NOTICES[failure][language],
  ...(failure === "walletUnknown" ? [RETRY[language]] : []),
];
const unique = (texts: string[]) => [...new Set(texts)];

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

/** When both quotes start, on this machine's clock: the one text here that a time zone changes. */
const startsAt = (locale: string) =>
  new Intl.DateTimeFormat(locale, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  })
    .format(new Date(ACCEPTED.proposed_start_at))
    .replace(/\s+/gu, " ");
const START: Record<Language, string> = { en: startsAt("en-US"), es: startsAt("es") };

/**
 * Every other text of the screen while a payment has not started, drawn or read by a screen
 * reader: each one whole and written out, never read from the catalog. A text that is not here,
 * or is here with words added, may speak of a charge, so it has to be read before it is listed.
 */
const SCREEN: Record<Language, readonly string[]> = {
  en: [
    "Back",
    "Your quotes",
    "Compare them and accept the one that fits.",
    `María P., Verified by John Got It, $180.50, Starts ${START.en}, About 2 h, Rated 4.8, 12 jobs, 8 years of experience, Quote accepted.`,
    `Dan K., Verified by John Got It, $250, Starts ${START.en}, About 2 h, Rated 4.8, 12 jobs, 8 years of experience, Expires in 6 h`,
    "$180.50",
    "$250",
    "Accepted",
    "Expires in 6 h",
    `Starts ${START.en}`,
    "About 2 h",
    "María P.",
    "Dan K.",
    "★ 4.8 · 12 jobs · 8 years of experience",
    "View profile",
    "View María P.'s profile",
    "View Dan K.'s profile",
    "What's included",
    "Replace the kitchen faucet and check the supply lines.",
    "Quote accepted.",
    "Total $180.50",
    "Pay $180.50",
    "Pay $180.50 for the quote from María P.",
  ],
  es: [
    "Atrás",
    "Tus presupuestos",
    "Compáralos y acepta el que te convenga.",
    `María P., Verificado por John Got It, 180,50 US$, Empieza el ${START.es}, Aprox. 2 h, Calificación 4,8, 12 trabajos, 8 años de experiencia, Presupuesto aceptado.`,
    `Dan K., Verificado por John Got It, 250 US$, Empieza el ${START.es}, Aprox. 2 h, Calificación 4,8, 12 trabajos, 8 años de experiencia, Vence en 6 h`,
    "180,50 US$",
    "250 US$",
    "Aceptado",
    "Vence en 6 h",
    `Empieza el ${START.es}`,
    "Aprox. 2 h",
    "María P.",
    "Dan K.",
    "★ 4,8 · 12 trabajos · 8 años de experiencia",
    "Ver perfil",
    "Ver el perfil de María P.",
    "Ver el perfil de Dan K.",
    "Qué incluye",
    "Replace the kitchen faucet and check the supply lines.",
    "Presupuesto aceptado.",
    "Total 180,50 US$",
    "Pagar 180,50 US$",
    "Pagar 180,50 US$ por el presupuesto de María P.",
  ],
};

/** A text as it reads: the spaces that only shape a line count as plain ones. */
const plain = (text: string) => text.replace(/[\s\u2060]+/gu, " ").trim();
/** The texts that are neither the screen's own, complete, nor this failure's notice. */
function strangers(texts: string[], language: Language, failure: PayFailure): string[] {
  const known = new Set([...SCREEN[language], ...noticeTexts(language, failure)]);
  return unique(texts.map(plain)).filter((text) => text !== "" && !known.has(text));
}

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
/** How long after the failure a late toast, announcement or dialog still counts. */
const LATE_SECONDS = 5;
const SPOKEN_PROPS = [
  "alt",
  "aria-valuetext",
  "accessibilityLabel",
  "accessibilityHint",
  "aria-label",
  "placeholder",
  "title",
];
/** Every text under a node, and every label, hint, value or action a screen reader takes from it. */
function words(node: unknown): string[] {
  if (Array.isArray(node)) return node.flatMap(words);
  const drawn = node as Drawn;
  if (typeof drawn === "string") return [drawn];
  if (!drawn) return [];
  const value = drawn.props?.accessibilityValue as AccessibilityValue | undefined;
  const actions = (drawn.props?.accessibilityActions ?? []) as AccessibilityActionInfo[];
  const spoken = [
    ...SPOKEN_PROPS.map((name) => drawn.props?.[name]),
    value?.text,
    ...actions.map((action) => action.label),
  ];
  return [...spoken.filter((text) => typeof text === "string"), ...words(drawn.children)];
}

const queued = () =>
  jest
    .mocked(AccessibilityInfo.announceForAccessibilityWithOptions)
    .mock.calls.map(([message]) => message);
const said = () => jest.mocked(AccessibilityInfo.announceForAccessibility).mock.calls.flat();

beforeEach(() => {
  fakeClock();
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
      expect(unique(words(notice))).toEqual(noticeTexts(lang, why));
      const { opens } = REACHED[why];
      const look = () => {
        expect(queued()).toEqual([`${title}. ${body}`]);
        expect(said()).toEqual(opens ? [expect.stringMatching(OPENING[opens][lang])] : []);
        // Around it: the screen's own texts, whole, and no other text, label, toast or dialog.
        const around = [
          ...words(screen.toJSON()),
          toast()?.message ?? "",
          ...alert.mock.calls.flat(),
        ];
        expect(strangers(around.map(String), lang, why)).toEqual([]);
      };
      look();
      // A sentence that comes a little later counts too.
      for (let second = 1; second <= LATE_SECONDS; second++) {
        await act(() => jest.advanceTimersByTimeAsync(1_000));
        look();
      }
    },
  );

  // The rule itself: a sentence about a charge is a stranger on its own, after a known message and
  // before one, and so is a notice that belongs to another failure.
  it.each([
    ["en", "No payment was made."],
    ["en", "You weren't charged."],
    ["en", "Nothing was taken from your card."],
    ["es", "No se hizo ningún pago."],
    ["es", "No se cobró nada."],
    ["es", "No se cargó nada a tu tarjeta."],
    // What this screen said before #903: a payment to come, and one that did not go through.
    ["en", "Payment comes next."],
    ["es", "Lo siguiente es el pago."],
    ["en", "Your payment didn't go through"],
    ["es", "Tu pago no se completó"],
  ] as const)("%s takes %s for a stranger wherever it stands", (language, claim) => {
    const own = [...SCREEN[language], ...noticeTexts(language, "offline")];
    expect(strangers(own, language, "offline")).toEqual([]);

    expect(strangers([...own, claim], language, "offline")).toEqual([claim]);
    for (const text of own) {
      const added = [`${text} ${claim}`, `${claim} ${text}`];
      expect(strangers(added, language, "offline")).toEqual(added);
    }
    const [other] = NOTICES.sheetFailed[language];
    expect(strangers([other], language, "offline")).toEqual([other]);
  });
});
