import type { QueryClient } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react-native";
import { router, unstable_useIsNavigating, useFocusEffect } from "expo-router";
import { allowScreenCaptureAsync, preventScreenCaptureAsync } from "expo-screen-capture";
import { StyleSheet } from "react-native";

import { ApiError, apiGet, apiPost, NetworkError } from "@/api";
import { dismissToast, toastStore } from "@/components/ui/toast";
import { openSetupSheet } from "@/features/payments/paymentSheet";
import { claimSheet } from "@/features/payments/sheetLock";
import i18n from "@/i18n";
import { bubbleShadow, tokens } from "@/theme";

import { deferred } from "../../../api/__tests__/helpers";
import type { Wallet } from "../cards";
import { PaymentMethodsScreen } from "../PaymentMethodsScreen";
import {
  AMEX,
  cachedWallet,
  card,
  DEFAULT_PATH,
  DISCOVER,
  JCB,
  MASTER,
  NEW,
  newQueryClient,
  renderWallet,
  SECRETS,
  settle,
  SETUP,
  SETUP_PATH,
  toast,
  VISA,
  WALLET_PATH,
} from "./helpers";

// The session the test is in; a sign-out or another sign-in moves it on.
let mockGeneration = 1;
jest.mock("@/api", () => ({
  ...jest.requireActual("../../../api/errors"),
  apiDelete: jest.fn(),
  apiGet: jest.fn(),
  apiPost: jest.fn(),
  isCurrentGeneration: jest.fn((generation: number) => generation === mockGeneration),
  sessionGeneration: jest.fn(() => mockGeneration),
}));
// Stripe's sheet, at the wallet's edge of it: how it ends is what the wallet acts on.
jest.mock("@/features/payments/paymentSheet", () => ({ openSetupSheet: jest.fn() }));
jest.mock("expo-router", () => ({
  router: { push: jest.fn(), back: jest.fn(), canGoBack: jest.fn(() => true), replace: jest.fn() },
  // The router is idle: a card opens on its first tap (a test that taps twice says otherwise).
  unstable_useIsNavigating: jest.fn(() => false),
  // The screen's capture block (#487): run by hand where a test focuses the screen.
  useFocusEffect: jest.fn(),
}));
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

/** What GET /v1/me/payment-methods answers now. */
let server: Wallet;
const post = jest.mocked(apiPost) as unknown as jest.Mock;
const sheet = jest.mocked(openSetupSheet);

/** The API as it behaves: a SetupIntent per ask, and a default call that moves the default. */
const answerPosts = () =>
  post.mockImplementation(async (path: string, _body: unknown, options: unknown) => {
    if (path === SETUP_PATH) return { ...SETUP };
    if (path !== DEFAULT_PATH) throw new Error(`unexpected ${path}`);
    const id = (options as { params: { payment_method_id: string } }).params.payment_method_id;
    server = server.map((saved) => ({ ...saved, is_default: saved.id === id }));
    return server.find((saved) => saved.id === id);
  });
const postsTo = (path: string) => post.mock.calls.filter(([asked]) => asked === path);

beforeEach(() => {
  mockGeneration = 1;
  server = [MASTER, VISA, AMEX];
  jest
    .mocked(apiGet)
    .mockReset()
    .mockImplementation((async () => server) as never);
  post.mockReset();
  answerPosts();
  sheet.mockReset().mockResolvedValue({ kind: "saved" });
  jest.mocked(router.push).mockClear();
  // Idle, whatever a test that lands a navigation left it at.
  jest.mocked(unstable_useIsNavigating).mockReturnValue(false);
  toastStore.setState({ current: null });
});

afterEach(async () => {
  await act(() => settle());
  dismissToast();
  await i18n.changeLanguage("en");
});

const open = async (client: QueryClient = newQueryClient()) => {
  const view = await renderWallet(<PaymentMethodsScreen />, client);
  return { client, view };
};
/** The cards peeking out of the pocket, front to back, as a screen reader names them. */
const strips = () =>
  screen
    .getAllByTestId(/^wallet-card-pm_[a-z]+$/)
    .map((strip) => strip.props.accessibilityLabel as string)
    .reverse();
/** The surface color of the cards peeking out of the pocket, front to back. */
const stripColors = () =>
  screen
    .getAllByTestId(/^wallet-card-pm_[a-z]+$/)
    .map((strip) => StyleSheet.flatten(strip.props.style).backgroundColor)
    .reverse();
/** The surface color of each card on screen, by its id. */
const colorsById = () =>
  Object.fromEntries(
    screen
      .getAllByTestId(/^wallet-card-pm_[a-z]+$/)
      .map((strip) => [
        (strip.props.testID as string).replace("wallet-card-", ""),
        StyleSheet.flatten(strip.props.style).backgroundColor,
      ]),
  );
const addButton = () => screen.getByTestId("payment-methods-add");
/** Lists the wallet again, as the refresh after a change does, and lets the answer land. */
const refresh = async (client: QueryClient) => {
  await act(() => client.invalidateQueries({ queryKey: ["payment-methods"], exact: true }));
  await act(() => settle());
};

const SUPPORT = "Tap a card to make it your default or to delete it.";
const REFRESH_FAILED = "We couldn't refresh your cards. What you see may be out of date.";
const TIMED_OUT = "Saving the card took too long";
const TIMED_OUT_BODY = "It may have been saved: check your cards before you try again.";
const SAVED_NOT_DEFAULT =
  "Card saved. We couldn't make it your default: open the card to try again.";
// A card's tones by its age (0 for the oldest): white, lime, deep green, then white again.
const WHITE = tokens.colors.white;
const LIME = tokens.colors["green-500"];
const GREEN = tokens.colors["green-700"];

describe("PaymentMethodsScreen", () => {
  it("shows the wallet: the default in front and named on the pocket, each card read in full", async () => {
    await open();

    expect(screen.getByRole("header", { name: "Payment methods" })).toBeOnTheScreen();
    const face = await screen.findByTestId("wallet-pocket-default");
    expect(face).toHaveTextContent("DefaultVisa •••• 4242");
    expect(face.props.accessibilityLabel).toBe("Default card: Visa ending 4242");
    expect(strips()).toEqual([
      "Visa ending 4242, expires 12 28, default",
      "Mastercard ending 4444, expires 03 30",
      "American Express ending 0005, expires 07 27",
    ]);
    const master = screen.getByTestId("wallet-card-pm_master");
    expect(within(master).getByText("Mastercard")).toBeOnTheScreen();
    expect(within(master).getByText("•••• 4444")).toBeOnTheScreen();
    // The expiry comes out with "See all", or with the card.
    expect(screen.queryByText("Expires 03/30")).toBeNull();
    expect(screen.getByText("Tap a card to make it your default or to delete it.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Add a card" })).toBeOnTheScreen();
  });

  it("holds the strips in one box before the pocket's face, so a screen reader reads the cards first", async () => {
    await open();
    await screen.findByTestId("wallet-pocket-default");
    const box = screen.getByTestId("wallet-strips");

    // Every strip is in the box, and the face is not.
    const stripIds = (nodes: { props: { testID?: string } }[]) =>
      nodes.map((node) => node.props.testID);
    expect(stripIds(within(box).getAllByTestId(/^wallet-card-pm_[a-z]+$/))).toEqual([
      "wallet-card-pm_amex",
      "wallet-card-pm_master",
      "wallet-card-pm_visa",
    ]);
    expect(stripIds(screen.getAllByTestId(/^wallet-card-pm_[a-z]+$/))).toEqual(
      stripIds(within(box).getAllByTestId(/^wallet-card-pm_[a-z]+$/)),
    );
    expect(within(box).queryByTestId("wallet-pocket-default")).toBeNull();
    // The box comes before the face in the tree.
    expect(stripIds(screen.getAllByTestId(/^wallet-(strips|pocket-default)$/))).toEqual([
      "wallet-strips",
      "wallet-pocket-default",
    ]);
    // A view of its own on Android, never flattened away, and raised as high as the face, so the
    // strips stay drawn over the wallet's back.
    expect(box.props.collapsable).toBe(false);
    const raised = StyleSheet.flatten(box.props.style).elevation;
    expect(raised).toBeGreaterThan(0);
    expect(raised).toBe(bubbleShadow.elevation);
    expect(raised).toBe(
      StyleSheet.flatten(screen.getByTestId("wallet-pocket-face").props.style).elevation,
    );
  });

  it("never gives the card right behind the front one the front card's color", async () => {
    // Saved Visa, Amex, Mastercard and Discover in that order, the first still the default: by
    // age, Visa and Discover share a tone, and in the stack Discover sits right behind Visa.
    server = [DISCOVER, MASTER, AMEX, VISA];
    const { client } = await open();
    await screen.findByTestId("wallet-pocket-default");

    expect(strips()).toEqual([
      "Visa ending 4242, expires 12 28, default",
      "Discover ending 1117, expires 12 28",
      "Mastercard ending 4444, expires 03 30",
    ]);
    const [front, behind, back] = stripColors();
    expect(front).toBe(WHITE);
    expect(behind).not.toBe(front);
    expect(back).not.toBe(behind);

    // See all: no two cards next to each other share a color either.
    await fireEvent.press(screen.getByRole("button", { name: "See all" }));
    const all = stripColors();
    expect(all).toHaveLength(4);
    all.slice(1).forEach((color, place) => expect(color).not.toBe(all[place]));
    // Every other card keeps the tone of its age.
    const before = colorsById();
    expect(before).toMatchObject({ pm_visa: WHITE, pm_amex: LIME, pm_master: GREEN });

    // Amex becomes the default: each color goes with its card, and Discover, no longer behind a
    // card of its tone, takes its own back.
    server = server.map((saved) => ({ ...saved, is_default: saved.id === "pm_amex" }));
    await refresh(client);

    expect(strips()[0]).toBe("American Express ending 0005, expires 07 27, default");
    expect(colorsById()).toEqual({
      pm_amex: before.pm_amex,
      pm_discover: WHITE,
      pm_master: before.pm_master,
      pm_visa: before.pm_visa,
    });
    const moved = stripColors();
    moved.slice(1).forEach((color, place) => expect(color).not.toBe(moved[place]));
  });

  it("a wallet of three cards: each card keeps the tone of its age, whichever is the default", async () => {
    server = [MASTER, AMEX, VISA];
    const { client } = await open();
    await screen.findByTestId("wallet-pocket-default");

    const byAge = { pm_visa: WHITE, pm_amex: LIME, pm_master: GREEN };
    expect(colorsById()).toEqual(byAge);
    expect(stripColors()).toEqual([WHITE, GREEN, LIME]);

    server = server.map((saved) => ({ ...saved, is_default: saved.id === "pm_master" }));
    await refresh(client);

    expect(strips()[0]).toBe("Mastercard ending 4444, expires 03 30, default");
    expect(colorsById()).toEqual(byAge);
    expect(stripColors()).toEqual([GREEN, LIME, WHITE]);
  });

  it("gives a card's brand a line of its own once it would wrap, so no word is broken", async () => {
    await open();
    const brand = await screen.findByTestId("wallet-card-pm_master-brand");

    // One line: the mark, the brand and the number stay side by side.
    await act(async () => fireEvent(brand, "textLayout", { nativeEvent: { lines: [{}] } }));
    expect(screen.queryByTestId("wallet-card-pm_master-stacked")).toBeNull();

    // The brand would wrap (large text, a narrow phone): it moves under the mark and the number.
    await act(async () => fireEvent(brand, "textLayout", { nativeEvent: { lines: [{}, {}] } }));
    const stacked = screen.getByTestId("wallet-card-pm_master-stacked");
    expect(stacked).toHaveTextContent("•••• 4444Mastercard");
    expect(screen.queryByTestId("wallet-card-pm_master-brand")).toBeNull();
    // The other cards keep their line, and the strip is still read out in full.
    expect(screen.getByTestId("wallet-card-pm_amex-brand")).toBeOnTheScreen();
    expect(screen.getByTestId("wallet-card-pm_master").props.accessibilityLabel).toBe(
      "Mastercard ending 4444, expires 03 30",
    );
  });

  it("keeps three cards in the pocket until See all brings every one out with its expiry", async () => {
    server = [MASTER, AMEX, VISA, DISCOVER, JCB];
    await open();

    const tab = await screen.findByRole("button", { name: "See all" });
    expect(tab).toBeCollapsed();
    expect(strips()).toHaveLength(3);
    expect(screen.queryByTestId("wallet-card-pm_jcb")).toBeNull();

    await fireEvent.press(tab);

    expect(screen.getByRole("button", { name: "Show less" })).toBeExpanded();
    expect(strips()).toEqual([
      "Visa ending 4242, expires 12 28, default",
      "Mastercard ending 4444, expires 03 30",
      "American Express ending 0005, expires 07 27",
      "Discover ending 1117, expires 12 28",
      "Card ending 0505, expires 12 28",
    ]);
    const visa = screen.getByTestId("wallet-card-pm_visa");
    expect(within(visa).getByText("Expires 12/28")).toBeOnTheScreen();
    expect(within(visa).getByTestId("wallet-card-pm_visa-default")).toHaveTextContent("Default");
    expect(screen.queryByTestId("wallet-card-pm_master-default")).toBeNull();

    await fireEvent.press(screen.getByRole("button", { name: "Show less" }));
    expect(strips()).toHaveLength(3);
  });

  it("opens a card when its strip is tapped", async () => {
    await open();

    await fireEvent.press(await screen.findByTestId("wallet-card-pm_master"));

    expect(router.push).toHaveBeenCalledWith({
      pathname: "/account/payment-methods/[id]",
      params: { id: "pm_master" },
    });
  });

  it("a double tap opens one sheet; once the router is idle again, a card opens again", async () => {
    const { view } = await open();
    const navigating = jest.mocked(unstable_useIsNavigating);
    const opened = (id: string) => [{ pathname: "/account/payment-methods/[id]", params: { id } }];

    // The router only queues the push: the wallet stays tappable until it lands.
    await fireEvent.press(await screen.findByTestId("wallet-card-pm_master"));
    await fireEvent.press(screen.getByTestId("wallet-card-pm_master"));
    expect(jest.mocked(router.push).mock.calls).toEqual([opened("pm_master")]);

    // While the push is on its way, another card opens nothing either.
    navigating.mockReturnValue(true);
    await view.rerender(<PaymentMethodsScreen />);
    await fireEvent.press(screen.getByTestId("wallet-card-pm_amex"));
    expect(jest.mocked(router.push).mock.calls).toEqual([opened("pm_master")]);

    // It landed, and the customer is back on the wallet: the router is idle.
    navigating.mockReturnValue(false);
    await view.rerender(<PaymentMethodsScreen />);
    await fireEvent.press(screen.getByTestId("wallet-card-pm_amex"));

    expect(jest.mocked(router.push).mock.calls).toEqual([opened("pm_master"), opened("pm_amex")]);
  });

  it("with cards but no default, the pocket says so and how to choose one", async () => {
    server = [MASTER, AMEX];
    await open();

    expect(await screen.findByTestId("wallet-pocket-none")).toHaveTextContent(
      "No default cardOpen a card to make it your default.",
    );
  });

  it("an empty wallet: the pocket itself is the one Add button", async () => {
    server = [];
    await open();

    const add = await screen.findByRole("button", { name: "Add a card" });
    expect(add.props.testID).toBe("wallet-pocket-add");
    expect(screen.getByText("No cards saved yet.")).toBeOnTheScreen();
    expect(screen.queryByRole("button", { name: "See all" })).toBeNull();
    expect(screen.queryByTestId("payment-methods-add")).toBeNull();
  });

  it("draws the wallet's outline while it loads", async () => {
    const list = deferred<Wallet>();
    jest.mocked(apiGet).mockReturnValue(list.promise as never);
    await open();

    expect(screen.getByTestId("payment-methods-loading")).toBeOnTheScreen();
    // The See all tab has its place in the outline too.
    expect(screen.getByTestId("payment-methods-loading-tab")).toBeOnTheScreen();
    expect(screen.queryByTestId("wallet-pocket")).toBeNull();
    // The support line waits for the list: what it says depends on whether there are cards.
    expect(screen.queryByTestId("payment-methods-support")).toBeNull();
    expect(screen.queryByText(SUPPORT)).toBeNull();
    expect(screen.queryByText("No cards saved yet.")).toBeNull();
    expect(screen.queryByTestId("payment-methods-stale")).toBeNull();

    await act(async () => list.resolve([VISA]));
    expect(await screen.findByTestId("wallet-pocket-default")).toBeOnTheScreen();
    expect(screen.queryByTestId("payment-methods-loading")).toBeNull();
    expect(screen.queryByTestId("payment-methods-loading-tab")).toBeNull();
    expect(screen.getByTestId("payment-methods-support")).toHaveTextContent(SUPPORT);
  });

  it("while the wallet loads, the support line's placeholder is laid out from the sentence it stands for", async () => {
    const list = deferred<Wallet>();
    jest.mocked(apiGet).mockReturnValue(list.promise as never);
    await open();

    // An invisible copy of a wallet's support sentence takes the lines that sentence will (two at
    // 320 dp, more with large text), so the wallet does not move when it lands. Nobody sees or
    // hears it.
    const placeholder = screen.getByText(SUPPORT, { includeHiddenElements: true });
    expect(placeholder).not.toBeVisible();
    expect(placeholder.props.importantForAccessibility).toBe("no-hide-descendants");
    expect(screen.queryByText(SUPPORT)).toBeNull();
    expect(screen.queryByTestId("payment-methods-support")).toBeNull();

    await act(async () => list.resolve([VISA]));

    const support = await screen.findByTestId("payment-methods-support");
    expect(support).toHaveTextContent(SUPPORT);
    expect(support).toBeVisible();
    // The placeholder is gone: the one copy of the sentence left is the support line itself.
    const copies = screen.getAllByText(SUPPORT, { includeHiddenElements: true });
    expect(copies).toHaveLength(1);
    expect(copies[0]).toBe(support);
  });

  it.each([
    ["offline", new NetworkError(false)],
    ["a 503", new ApiError(503, "payments_unavailable")],
  ])(
    "a refresh that fails (%s) keeps the wallet on screen, says it may be out of date and offers a retry",
    async (_case, error) => {
      const { client } = await open();
      await screen.findByTestId("wallet-pocket-default");
      jest.mocked(apiGet).mockRejectedValueOnce(error);

      await refresh(client);

      // The wallet as last listed stays: the pocket, its default, its cards and Add.
      expect(screen.getByTestId("wallet-pocket-default")).toHaveTextContent(
        "DefaultVisa •••• 4242",
      );
      expect(strips()).toEqual([
        "Visa ending 4242, expires 12 28, default",
        "Mastercard ending 4444, expires 03 30",
        "American Express ending 0005, expires 07 27",
      ]);
      expect(addButton()).toBeEnabled();
      // Not the notice of a wallet that never loaded: this one did.
      expect(screen.queryByTestId("payment-methods-failed")).toBeNull();
      const notice = screen.getByTestId("payment-methods-stale");
      expect(within(notice).getByText(REFRESH_FAILED)).toBeOnTheScreen();
      const listed = jest.mocked(apiGet).mock.calls.length;

      await fireEvent.press(within(notice).getByTestId("payment-methods-refresh"));

      await waitFor(() => expect(screen.queryByTestId("payment-methods-stale")).toBeNull());
      expect(
        jest
          .mocked(apiGet)
          .mock.calls.slice(listed)
          .map(([path]) => path),
      ).toEqual([WALLET_PATH]);
      expect(screen.getByTestId("wallet-pocket-default")).toBeOnTheScreen();
      expect(screen.queryByTestId("payment-methods-failed")).toBeNull();
    },
  );

  it("with cards but no default and a refresh that fails, the pocket does not claim there is none", async () => {
    server = [MASTER, AMEX];
    const { client } = await open();
    await screen.findByTestId("wallet-pocket-none");
    jest.mocked(apiGet).mockRejectedValueOnce(new NetworkError(false));

    await refresh(client);

    // The server may have a default by now (one chosen after a delete): the face makes no claim.
    expect(screen.getByTestId("wallet-pocket-stale")).toHaveTextContent(
      "Couldn't check your default card",
    );
    expect(screen.queryByTestId("wallet-pocket-none")).toBeNull();
    expect(screen.queryByText("No default card")).toBeNull();
    expect(screen.queryByText("Open a card to make it your default.")).toBeNull();
    expect(
      within(screen.getByTestId("payment-methods-stale")).getByText(REFRESH_FAILED),
    ).toBeOnTheScreen();

    // Listed again, the server's word is what the face says.
    await fireEvent.press(screen.getByTestId("payment-methods-refresh"));

    expect(await screen.findByTestId("wallet-pocket-none")).toHaveTextContent(
      "No default cardOpen a card to make it your default.",
    );
    expect(screen.queryByTestId("wallet-pocket-stale")).toBeNull();
    expect(screen.queryByTestId("payment-methods-stale")).toBeNull();
  });

  it.each([
    [new ApiError(503, "payments_unavailable"), "Your cards aren't available right now."],
    [new ApiError(503, "not_configured"), "Your cards aren't available right now."],
    [new NetworkError(false), "You're offline. Connect to see your cards."],
    [new ApiError(500, "internal_error"), "We couldn't load your cards."],
  ])("a wallet that cannot load (case %#) says so and offers a retry", async (error, message) => {
    jest.mocked(apiGet).mockRejectedValueOnce(error);
    await open();

    const notice = await screen.findByTestId("payment-methods-failed");
    expect(within(notice).getByText(message, { exact: false })).toBeOnTheScreen();
    // No pocket, no Add: the wallet is not known.
    expect(screen.queryByTestId("wallet-pocket")).toBeNull();
    expect(screen.queryByText("Add a card")).toBeNull();
    expect(apiGet).toHaveBeenCalledTimes(1);

    await fireEvent.press(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByTestId("wallet-pocket-default")).toBeOnTheScreen();
    expect(screen.queryByTestId("payment-methods-failed")).toBeNull();
  });

  it("reads in Spanish", async () => {
    await i18n.changeLanguage("es");
    await open();

    expect(screen.getByRole("header", { name: "Métodos de pago" })).toBeOnTheScreen();
    const face = await screen.findByTestId("wallet-pocket-default");
    expect(face.props.accessibilityLabel).toBe("Tarjeta predeterminada: Visa terminada en 4242");
    expect(screen.getByRole("button", { name: "Ver todas" })).toBeOnTheScreen();
    expect(screen.getByRole("button", { name: "Agregar tarjeta" })).toBeOnTheScreen();
  });
});

describe("Add a card", () => {
  /** Stripe saves the card while its sheet is up: the server lists it from then on. */
  const sheetSaves = (saved = NEW) =>
    sheet.mockImplementation(async () => {
      server = [saved, ...server];
      return { kind: "saved" };
    });

  it("asks for a SetupIntent, opens Stripe's sheet with it, and makes the first card the default", async () => {
    server = [];
    sheetSaves();
    const { client } = await open();

    await fireEvent.press(await screen.findByRole("button", { name: "Add a card" }));
    await act(() => settle());

    expect(postsTo(SETUP_PATH)).toEqual([[SETUP_PATH, undefined, { auth: true, generation: 1 }]]);
    expect(sheet).toHaveBeenCalledTimes(1);
    expect(sheet.mock.calls[0][0]).toEqual(SETUP);
    expect(sheet.mock.calls[0][1]).toMatchObject({ merchantName: "John Got It" });
    // The API never makes the first card the default by itself: the app asks for it.
    expect(postsTo(DEFAULT_PATH)).toEqual([
      [
        DEFAULT_PATH,
        undefined,
        { auth: true, generation: 1, params: { payment_method_id: "pm_new" } },
      ],
    ]);
    expect(cachedWallet(client)).toEqual(["pm_new*"]);
    expect(screen.getByTestId("wallet-pocket-default")).toHaveTextContent("DefaultVisa •••• 5556");
    expect(toast()).toEqual({ message: "Card saved.", tone: "success" });
  });

  it("leaves the default alone when the wallet already has one", async () => {
    sheetSaves();
    const { client } = await open();

    await fireEvent.press(await screen.findByTestId("payment-methods-add"));
    await act(() => settle());

    expect(postsTo(DEFAULT_PATH)).toEqual([]);
    expect(cachedWallet(client)).toEqual(["pm_new", "pm_master", "pm_visa*", "pm_amex"]);
    expect(toast()).toEqual({ message: "Card saved.", tone: "success" });
  });

  it("with cards but no default, the new card becomes it, not an older one", async () => {
    server = [MASTER, AMEX];
    sheetSaves();
    const { client } = await open();

    await fireEvent.press(await screen.findByTestId("payment-methods-add"));
    await act(() => settle());

    expect(postsTo(DEFAULT_PATH).map(([, , options]) => options.params)).toEqual([
      { payment_method_id: "pm_new" },
    ]);
    expect(cachedWallet(client)).toEqual(["pm_new*", "pm_master", "pm_amex"]);
  });

  it("closing the sheet changes nothing and says nothing", async () => {
    sheet.mockResolvedValue({ kind: "canceled" });
    const { client } = await open();
    await screen.findByTestId("payment-methods-add");
    const listed = jest.mocked(apiGet).mock.calls.length;

    await fireEvent.press(addButton());
    await act(() => settle());

    expect(sheet).toHaveBeenCalledTimes(1);
    expect(jest.mocked(apiGet).mock.calls).toHaveLength(listed);
    expect(postsTo(DEFAULT_PATH)).toEqual([]);
    expect(cachedWallet(client)).toEqual(["pm_master", "pm_visa*", "pm_amex"]);
    expect(toast()).toBeNull();
    expect(screen.queryByTestId("payment-methods-add-failed")).toBeNull();
    expect(addButton()).toBeEnabled();
  });

  it.each([
    ["failed", "The card wasn't saved", "Try again, or use another card."],
    ["unavailable", "The card form couldn't open", "Nothing was saved. Please try again."],
  ] as const)(
    "a sheet that ends %s says so calmly and lists nothing again",
    async (reason, title, body) => {
      sheet.mockResolvedValue({ kind: "failed", reason });
      await open();
      await screen.findByTestId("payment-methods-add");
      const listed = jest.mocked(apiGet).mock.calls.length;

      await fireEvent.press(addButton());
      await act(() => settle());

      const notice = screen.getByTestId("payment-methods-add-failed");
      expect(within(notice).getByText(title)).toBeOnTheScreen();
      expect(within(notice).getByText(body)).toBeOnTheScreen();
      // No card can have been saved: the wallet is not listed again.
      expect(jest.mocked(apiGet).mock.calls).toHaveLength(listed);
      expect(postsTo(DEFAULT_PATH)).toEqual([]);
      expect(toast()).toBeNull();

      // The next try clears it.
      sheet.mockResolvedValue({ kind: "canceled" });
      await fireEvent.press(addButton());
      await act(() => settle());
      expect(screen.queryByTestId("payment-methods-add-failed")).toBeNull();
    },
  );

  it("a sheet that times out with nothing saved: lists the wallet again, crowns no older card, and says to check", async () => {
    server = [MASTER, AMEX];
    sheet.mockResolvedValue({ kind: "failed", reason: "timeout" });
    const { client } = await open();
    await screen.findByTestId("payment-methods-add");
    const listed = jest.mocked(apiGet).mock.calls.length;

    await fireEvent.press(addButton());
    await act(() => settle());

    const notice = screen.getByTestId("payment-methods-add-failed");
    expect(within(notice).getByText(TIMED_OUT)).toBeOnTheScreen();
    expect(within(notice).getByText(TIMED_OUT_BODY)).toBeOnTheScreen();
    // Stripe may have saved it all the same: the wallet is listed once more, for the session that
    // asked...
    expect(jest.mocked(apiGet).mock.calls.slice(listed)).toEqual([
      [WALLET_PATH, { auth: true, generation: 1 }],
    ]);
    // ...and with no new card in it, no card is made the default, an older one least of all.
    expect(postsTo(DEFAULT_PATH)).toEqual([]);
    expect(cachedWallet(client)).toEqual(["pm_master", "pm_amex"]);
    expect(screen.getByTestId("wallet-pocket-none")).toHaveTextContent(/No default card/);
    expect(toast()).toBeNull();

    // The next try clears it.
    sheet.mockResolvedValue({ kind: "canceled" });
    await fireEvent.press(addButton());
    await act(() => settle());
    expect(screen.queryByTestId("payment-methods-add-failed")).toBeNull();
  });

  it("a sheet that times out after Stripe saved the card: the new card gets the default, and the notice still says it took too long", async () => {
    server = [MASTER, AMEX];
    sheet.mockImplementation(async () => {
      server = [NEW, ...server];
      return { kind: "failed", reason: "timeout" };
    });
    const { client } = await open();

    await fireEvent.press(await screen.findByTestId("payment-methods-add"));
    await act(() => settle());

    // The card the list shows that was not in the wallet before, not an older one.
    expect(postsTo(DEFAULT_PATH)).toEqual([
      [
        DEFAULT_PATH,
        undefined,
        { auth: true, generation: 1, params: { payment_method_id: "pm_new" } },
      ],
    ]);
    expect(cachedWallet(client)).toEqual(["pm_new*", "pm_master", "pm_amex"]);
    expect(screen.getByTestId("wallet-pocket-default")).toHaveTextContent("DefaultVisa •••• 5556");
    // The sheet never said it saved: no "Card saved.", the notice says what happened.
    const notice = screen.getByTestId("payment-methods-add-failed");
    expect(within(notice).getByText(TIMED_OUT)).toBeOnTheScreen();
    expect(within(notice).getByText(TIMED_OUT_BODY)).toBeOnTheScreen();
    expect(toast()).toBeNull();
  });

  it.each([
    [new ApiError(503, "payments_unavailable"), "Cards can't be added right now"],
    [new ApiError(503, "not_configured"), "Cards can't be added right now"],
    [new NetworkError(false), "No connection"],
    [new ApiError(429, "rate_limited"), "That's a lot of tries at once"],
    [new ApiError(500, "internal_error"), "We couldn't start adding a card"],
  ])(
    "when the SetupIntent is refused (case %#): a calm notice and no sheet",
    async (error, title) => {
      post.mockRejectedValueOnce(error);
      await open();

      await fireEvent.press(await screen.findByTestId("payment-methods-add"));
      await act(() => settle());

      expect(sheet).not.toHaveBeenCalled();
      expect(
        within(screen.getByTestId("payment-methods-add-failed")).getByText(title),
      ).toBeOnTheScreen();
      expect(addButton()).toBeEnabled();
    },
  );

  it("saved, but the default call is refused: says the card is saved and how to finish", async () => {
    server = [];
    sheetSaves();
    post.mockImplementation(async (path: string) => {
      if (path === SETUP_PATH) return { ...SETUP };
      throw new ApiError(503, "payments_unavailable");
    });
    const { client } = await open();

    await fireEvent.press(await screen.findByRole("button", { name: "Add a card" }));
    await act(() => settle());

    expect(cachedWallet(client)).toEqual(["pm_new"]);
    expect(screen.getByTestId("wallet-pocket-none")).toHaveTextContent(/No default card/);
    expect(toast()).toEqual({
      message: "Card saved. We couldn't make it your default: open the card to try again.",
      tone: "neutral",
    });
  });

  it("the cached default was deleted elsewhere: the list says the rule is owed, and a refused call says so", async () => {
    server = [VISA];
    const { client } = await open();
    await screen.findByTestId("wallet-pocket-default");
    // Visa is deleted on another device: the server's wallet is empty, this one still shows Visa
    // as the default when Add is tapped. Stripe then saves the new card, the only one listed.
    server = [];
    sheetSaves();
    post.mockImplementation(async (path: string) => {
      if (path === SETUP_PATH) return { ...SETUP };
      throw new ApiError(503, "payments_unavailable");
    });
    expect(cachedWallet(client)).toEqual(["pm_visa*"]);

    await fireEvent.press(addButton());
    await act(() => settle());

    // The list has no default: the new card is asked to be it...
    expect(postsTo(DEFAULT_PATH).map(([, , options]) => options.params)).toEqual([
      { payment_method_id: "pm_new" },
    ]);
    // ...and that was refused: the card is saved, but not the default, and the toast says so.
    expect(toast()).toEqual({ message: SAVED_NOT_DEFAULT, tone: "neutral" });
    expect(cachedWallet(client)).toEqual(["pm_new"]);
    expect(screen.getByTestId("wallet-pocket-none")).toHaveTextContent(/No default card/);
  });

  it("saved, but the wallet cannot be listed: with a default before, nothing is owed", async () => {
    sheetSaves();
    await open();
    await screen.findByTestId("payment-methods-add");
    jest.mocked(apiGet).mockRejectedValueOnce(new NetworkError(false));

    await fireEvent.press(addButton());
    await act(() => settle());

    expect(postsTo(DEFAULT_PATH)).toEqual([]);
    expect(toast()).toEqual({ message: "Card saved.", tone: "success" });
    // Listed once more afterwards: the new card shows.
    expect(await screen.findByTestId("wallet-card-pm_new")).toBeOnTheScreen();
  });

  it("is busy from the tap until it ends, and a second tap opens no second sheet", async () => {
    const setup = deferred<typeof SETUP>();
    post.mockReturnValueOnce(setup.promise);
    sheet.mockResolvedValue({ kind: "canceled" });
    await open();

    await fireEvent.press(await screen.findByTestId("payment-methods-add"));
    expect(addButton()).toBeDisabled();
    await fireEvent.press(addButton());
    await act(async () => setup.resolve(SETUP));
    await act(() => settle());

    expect(postsTo(SETUP_PATH)).toHaveLength(1);
    expect(sheet).toHaveBeenCalledTimes(1);
    expect(addButton()).toBeEnabled();
  });

  it("opens no sheet over another sheet of the app, a payment's included; once that one closed, it does (#565)", async () => {
    sheet.mockResolvedValue({ kind: "canceled" });
    await open();
    const release = claimSheet();
    try {
      await fireEvent.press(await screen.findByTestId("payment-methods-add"));
      await act(() => settle());

      expect(postsTo(SETUP_PATH)).toHaveLength(0);
      expect(sheet).not.toHaveBeenCalled();
      expect(toast()).toBeNull();
      expect(addButton()).toBeEnabled();
    } finally {
      release?.();
    }

    await fireEvent.press(addButton());
    await act(() => settle());

    expect(postsTo(SETUP_PATH)).toHaveLength(1);
    expect(sheet).toHaveBeenCalledTimes(1);
    // The wallet's own add took the app's one sheet, and gave it back.
    const next = claimSheet();
    expect(next).not.toBeNull();
    next?.();
  });

  it("the screen leaving while the SetupIntent is on its way: the sheet is not wanted", async () => {
    const setup = deferred<typeof SETUP>();
    post.mockReturnValueOnce(setup.promise);
    // What the real sheet checks before it opens anything. Recorded, and asserted below: addCard
    // catches whatever the sheet throws, an assertion's error too.
    let seen: { wanted: boolean; aborted: boolean | undefined } | undefined;
    sheet.mockImplementation(async (_setup, { stillWanted, signal }) => {
      seen = { wanted: stillWanted(), aborted: signal?.aborted };
      return { kind: "superseded" };
    });
    const { view } = await open();

    await fireEvent.press(await screen.findByTestId("payment-methods-add"));
    await view.unmount();
    await act(async () => setup.resolve(SETUP));
    await act(() => settle());

    expect(sheet).toHaveBeenCalledTimes(1);
    expect(seen).toEqual({ wanted: false, aborted: true });
    expect(toast()).toBeNull();
  });

  it("an add of a session that ended opens no sheet and touches nothing of the next one", async () => {
    const setup = deferred<typeof SETUP>();
    post.mockReturnValueOnce(setup.promise);
    const { client } = await open();

    await fireEvent.press(await screen.findByTestId("payment-methods-add"));
    // A sign-out, then another account: the cache is cleared and holds that account's wallet.
    await act(async () => {
      mockGeneration = 2;
      server = [card({ id: "pm_other", is_default: true })];
      client.clear();
      client.setQueryData(["payment-methods"], server);
    });
    await act(async () => setup.resolve(SETUP));
    await act(() => settle());

    expect(sheet).not.toHaveBeenCalled();
    expect(postsTo(DEFAULT_PATH)).toEqual([]);
    expect(cachedWallet(client)).toEqual(["pm_other*"]);
    expect(toast()).toBeNull();
  });

  it("a card saved as the session ends is not shown to the next one", async () => {
    server = [];
    const { client } = await open();
    sheet.mockImplementation(async () => {
      mockGeneration = 2;
      client.clear();
      return { kind: "saved" };
    });
    const listed = jest.mocked(apiGet).mock.calls.length;

    await fireEvent.press(await screen.findByRole("button", { name: "Add a card" }));
    await act(() => settle());

    // No list, no default call and no toast in the first session's name.
    expect(postsTo(DEFAULT_PATH)).toEqual([]);
    expect(toast()).toBeNull();
    expect(
      jest
        .mocked(apiGet)
        .mock.calls.slice(listed)
        .filter(([, options]) => (options as { generation?: number }).generation === 1),
    ).toEqual([]);
  });

  it("keeps and logs nothing of Stripe's secrets, and no card detail is in a cache key", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((method) =>
      jest.spyOn(console, method).mockImplementation(),
    );
    server = [];
    sheetSaves();
    const { client } = await open();

    await fireEvent.press(await screen.findByRole("button", { name: "Add a card" }));
    await act(() => settle());
    expect(cachedWallet(client)).toEqual(["pm_new*"]);

    const logged = spies.flatMap((spy) => spy.mock.calls.map((args) => JSON.stringify(args)));
    spies.forEach((spy) => spy.mockRestore());
    const queries = client.getQueryCache().getAll();
    const mutations = client.getMutationCache().getAll();
    const kept = JSON.stringify([
      queries.map((query) => [query.queryKey, query.state.data]),
      mutations.map((mutation) => [mutation.options.mutationKey, mutation.state]),
      toastStore.getState(),
    ]);
    for (const secret of SECRETS) {
      expect(kept).not.toContain(secret);
      expect(logged.join("\n")).not.toContain(secret);
    }
    // The card's id and digits are data, never part of a key or of a log line.
    expect(queries.map((query) => query.queryHash)).toEqual(['["payment-methods"]']);
    expect(mutations.map((mutation) => mutation.options.mutationKey)).toEqual([
      ["payment-methods", "change"],
    ]);
    expect(logged.filter((line) => /pm_new|5556/.test(line))).toEqual([]);
    // Of a card the app holds exactly these fields.
    expect(Object.keys(client.getQueryData<Wallet>(["payment-methods"])![0]).sort()).toEqual([
      "brand",
      "exp_month",
      "exp_year",
      "id",
      "is_default",
      "last4",
    ]);
  });

  it("asks the wallet under its one path, with the session's sign-in", async () => {
    await open();
    await screen.findByTestId("wallet-pocket-default");

    expect(jest.mocked(apiGet).mock.calls.map(([path]) => path)).toEqual([WALLET_PATH]);
    expect(jest.mocked(apiGet).mock.calls[0][1]).toMatchObject({ auth: true });
  });
});

describe("screen capture (#487)", () => {
  it("is blocked while the wallet is in front, and released on blur", async () => {
    await open();
    const [effect] = jest.mocked(useFocusEffect).mock.calls.at(-1) as [() => (() => void) | void];
    jest.mocked(preventScreenCaptureAsync).mockClear();
    jest.mocked(allowScreenCaptureAsync).mockClear();

    const blur = effect(); // the screen comes into focus
    expect(preventScreenCaptureAsync).toHaveBeenCalledWith(
      expect.stringMatching(/^payment-methods#/),
    );
    expect(allowScreenCaptureAsync).not.toHaveBeenCalled();
    blur?.(); // and leaves it
    expect(allowScreenCaptureAsync).toHaveBeenCalledWith(
      expect.stringMatching(/^payment-methods#/),
    );
  });
});
