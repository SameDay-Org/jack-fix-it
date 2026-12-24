import "@/i18n";

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react-native";
import { router } from "expo-router";
import {
  FlatList,
  Keyboard,
  Platform,
  RefreshControl,
  StyleSheet,
  type KeyboardEvent,
  type KeyboardEventName,
  type RefreshControlProps,
} from "react-native";

import { ApiError, apiGet, apiPost, NetworkError, useSession } from "@/api";
import { dismissToast, toastStore } from "@/components/ui/toast";

import { deferred } from "../../../api/__tests__/helpers";
import { supportChatsQueryKey, unreadTotal, type SupportChat, type SupportChatPage } from "../api";
import { SupportChatsScreen } from "../SupportChatsScreen";
import {
  chat,
  chatCursors,
  chatId,
  chatsPage,
  freezeClock,
  isFocused,
  METRICS,
  navigation,
  newQueryClient,
  OPEN,
  renderWithQuery,
  routeChats,
  signedIn,
  WAITING,
  type Answers,
} from "./helpers";

jest.mock("@/api", () => jest.requireActual("./helpers").apiMock());
jest.mock("expo-router", () => jest.requireActual("./helpers").routerMock);
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);
// Reduce Motion on: the skeletons' endless pulse would otherwise keep the run busy.
jest.mock("react-native-reanimated", () => ({
  __esModule: true,
  ...jest.requireActual<typeof import("react-native-reanimated")>("react-native-reanimated"),
  useReducedMotion: jest.fn(() => true),
}));

const HIDDEN = { includeHiddenElements: true };
const ROW_ID = /^support-chat-[0-9a-f-]{36}$/;
const rowIds = () => screen.queryAllByTestId(ROW_ID).map((row) => row.props.testID as string);
const row = (n: number) => `support-chat-${chatId(n)}`;
const mockApiGet = jest.mocked(apiGet);
const toast = () => toastStore.getState().current;

let answers: Answers;

function pullToRefresh(): void {
  const mock = RefreshControl as unknown as { latestRef: { props: RefreshControlProps } | null };
  mock.latestRef?.props.onRefresh?.();
}
const nearEnd = () => fireEvent(screen.getByTestId("support-chats-list"), "onEndReached");

beforeEach(() => {
  freezeClock();
  navigation.reset();
  answers = new Map([[undefined, chatsPage([chat(1), chat(2)])]]);
  jest.mocked(useSession).mockReturnValue(signedIn({ role: "pro" }));
  mockApiGet.mockReset();
  routeChats(mockApiGet, answers);
  toastStore.getState().current = null;
});

afterEach(() => {
  dismissToast();
  jest.useRealTimers();
});

describe("SupportChatsScreen: what it shows", () => {
  it("skeletons while the first page is on its way: no form, no row, never a bare spinner", async () => {
    const first = deferred<SupportChatPage>();
    mockApiGet.mockImplementation((() => first.promise) as unknown as typeof apiGet);
    await renderWithQuery(<SupportChatsScreen />);

    expect(screen.getByText("Live chat")).toBeTruthy();
    expect(screen.getByTestId("support-chats-loading", HIDDEN)).toBeTruthy();
    expect(screen.queryByTestId("support-chat-start")).toBeNull();

    await act(async () => first.resolve(chatsPage([])));
    expect(await screen.findByTestId("support-chat-start")).toBeTruthy();
    expect(screen.queryByTestId("support-chats-loading", HIDDEN)).toBeNull();
  });

  it("no conversation yet: the form that starts one, and a line saying they stay here", async () => {
    answers.set(undefined, chatsPage([]));
    await renderWithQuery(<SupportChatsScreen />);

    expect(await screen.findByTestId("support-chat-start")).toBeTruthy();
    expect(screen.getByText("Start a conversation")).toBeTruthy();
    expect(screen.getByTestId("support-chats-empty")).toBeTruthy();
    expect(screen.getByText("No conversations yet")).toBeTruthy();
    expect(screen.queryByText("Past conversations")).toBeNull();
  });

  it("waiting for the team: the conversation on top in the form's place, and the past ones below", async () => {
    answers.set(undefined, chatsPage([WAITING, chat(1), chat(2, { unread_count: 1 })]));
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByTestId(row(0));

    expect(screen.queryByTestId("support-chat-start")).toBeNull();
    expect(screen.queryByTestId("support-chats-empty")).toBeNull();
    expect(screen.getByLabelText("Payout question, Waiting for the team, Today")).toBeTruthy();
    expect(screen.getByTestId(`${row(0)}-waiting`, HIDDEN)).toHaveTextContent(
      "You can write as soon as someone on the team joins.",
    );
    expect(screen.queryByTestId(`${row(0)}-unread`, HIDDEN)).toBeNull();
    // The past ones, newest first as the API lists them, under their heading.
    expect(screen.getByText("Past conversations")).toBeTruthy();
    expect(rowIds()).toEqual([row(0), row(1), row(2)]);
    expect(screen.getByLabelText("Question 1, Closed, Yesterday")).toBeTruthy();
    expect(screen.getByLabelText("Question 2, Closed, Oct 26, 1 unread message")).toBeTruthy();
    // A closed one keeps a dot, with no number in it.
    expect(screen.getByTestId(`${row(2)}-unread`, HIDDEN)).not.toHaveTextContent(/\d/);
    expect(screen.queryByTestId(`${row(1)}-unread`, HIDDEN)).toBeNull();
    expect(screen.queryByTestId(`${row(1)}-waiting`, HIDDEN)).toBeNull();
  });

  it.each([
    [2, "2", "Payout question, Open, Today, 2 unread messages"],
    [100, "99+", "Payout question, Open, Today, 100 unread messages"],
  ])(
    "open with %i unread: the count on the conversation, in words for a reader",
    async (count, shown, label) => {
      answers.set(undefined, chatsPage([{ ...OPEN, unread_count: count }]));
      await renderWithQuery(<SupportChatsScreen />);
      await screen.findByTestId(row(0));

      expect(screen.getByTestId(`${row(0)}-unread`, HIDDEN)).toHaveTextContent(shown);
      expect(screen.getByLabelText(label)).toBeTruthy();
      expect(screen.queryByTestId(`${row(0)}-waiting`, HIDDEN)).toBeNull();
      // One going and none before it: no heading, and no "nothing yet" either.
      expect(screen.queryByText("Past conversations")).toBeNull();
      expect(screen.queryByTestId("support-chats-empty")).toBeNull();
    },
  );

  it("a subject is shown as typed, never as markup", async () => {
    answers.set(undefined, chatsPage([chat(1, { subject: "<b>Fees</b> & {{name}}" })]));
    await renderWithQuery(<SupportChatsScreen />);
    expect(await screen.findByLabelText("<b>Fees</b> & {{name}}, Closed, Yesterday")).toBeTruthy();
  });

  it("asks nothing for a customer", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role: "customer" }));
    await renderWithQuery(<SupportChatsScreen />);
    await act(async () => undefined);
    expect(mockApiGet).not.toHaveBeenCalled();
  });

  it.each([
    ["offline", new NetworkError(false, new Error("down")), "No connection"],
    ["busy", new ApiError(429, "rate_limited"), "Too many tries"],
    ["generic", new ApiError(500, "internal_error"), "Your conversations didn't load"],
  ])(
    "%s on the first page: says so, with a retry that loads the list",
    async (kind, error, title) => {
      answers.set(undefined, error);
      await renderWithQuery(<SupportChatsScreen />);

      expect(await screen.findByTestId(`support-chats-error-${kind}`)).toBeTruthy();
      expect(screen.getByText(title)).toBeTruthy();
      expect(screen.queryByTestId("support-chat-start")).toBeNull();

      answers.set(undefined, chatsPage([chat(1)]));
      await act(async () => {
        await fireEvent.press(screen.getByTestId(`support-chats-error-${kind}-action`));
      });
      expect(await screen.findByTestId(row(1))).toBeTruthy();
      expect(screen.getByTestId("support-chat-start")).toBeTruthy();
    },
  );
});

describe("SupportChatsScreen: pages, pulls and returns", () => {
  it("loads the next page on the cursor as the end nears and appends it, each conversation once", async () => {
    answers.set(undefined, chatsPage([chat(1), chat(2)], "c1"));
    answers.set("c1", chatsPage([chat(2), chat(3)], "c2"));
    answers.set("c2", chatsPage([chat(4)]));
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByTestId(row(2));

    await act(async () => nearEnd());
    await screen.findByTestId(row(3));
    await act(async () => nearEnd());
    await screen.findByTestId(row(4));
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, "c1", "c2"]);
    expect(rowIds()).toEqual([1, 2, 3, 4].map(row));

    // The last page has no cursor: nothing more is asked for.
    await act(async () => nearEnd());
    expect(chatCursors(mockApiGet)).toHaveLength(3);
  });

  it("a next page that fails keeps the rows and offers the same page again", async () => {
    answers.set(undefined, chatsPage([chat(1)], "c1"));
    answers.set("c1", new NetworkError(false, new Error("down")));
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByTestId(row(1));

    await act(async () => nearEnd());
    expect(await screen.findByTestId("support-chats-next-page-error")).toBeTruthy();
    expect(screen.getByText("More conversations didn't load.")).toBeTruthy();
    expect(rowIds()).toEqual([row(1)]);
    // Nearing the end again asks nothing by itself: the retry is the pro's.
    await act(async () => nearEnd());
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, "c1"]);

    answers.set("c1", chatsPage([chat(2)]));
    await act(async () => {
      await fireEvent.press(screen.getByTestId("support-chats-next-page-error-action"));
    });
    expect(await screen.findByTestId(row(2))).toBeTruthy();
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, "c1", "c1"]);
  });

  it("a pull asks for the first page alone, however deep the list went", async () => {
    answers.set(undefined, chatsPage([chat(1)], "c1"));
    answers.set("c1", chatsPage([chat(2)]));
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByTestId(row(1));
    await act(async () => nearEnd());
    await screen.findByTestId(row(2));

    answers.set(undefined, chatsPage([WAITING, chat(1)], "c1"));
    await act(async () => pullToRefresh());
    await screen.findByTestId(row(0));

    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, "c1", undefined]);
    // The new conversation took the form's place; the deeper page is asked for again on the way down.
    expect(screen.queryByTestId("support-chat-start")).toBeNull();
    expect(rowIds()).toEqual([row(0), row(1)]);
  });

  it("a pull while the next page is on its way drops that page and reads the first one anew", async () => {
    answers.set(undefined, chatsPage([chat(1)], "c1"));
    const client = newQueryClient();
    await renderWithQuery(<SupportChatsScreen />, client);
    await screen.findByTestId(row(1));

    const next = deferred<SupportChatPage>();
    mockApiGet.mockImplementationOnce((() => next.promise) as unknown as typeof apiGet);
    await act(async () => nearEnd());
    await screen.findByTestId("support-chats-next-page", HIDDEN);
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, "c1"]);

    // A conversation started on another phone meanwhile: only a new first page shows it.
    answers.set(undefined, chatsPage([WAITING, chat(1)], "c1"));
    await act(async () => pullToRefresh());
    // It shows before the dropped page answers: the pull did not wait behind it.
    await screen.findByTestId(row(0));
    await act(async () => next.resolve(chatsPage([chat(2)])));
    await waitFor(() => expect(client.isFetching()).toBe(0));

    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, "c1", undefined]);
    expect(screen.queryByTestId("support-chat-start")).toBeNull();
    // The late page is not appended to the new list, and it was dropped, not failed.
    expect(rowIds()).toEqual([row(0), row(1)]);
    expect(screen.queryByTestId("support-chats-next-page", HIDDEN)).toBeNull();
    expect(screen.queryByTestId("support-chats-next-page-error")).toBeNull();
    expect(toast()).toBeNull();

    // The end of the list asks for it again, on the new first page's cursor.
    answers.set("c1", chatsPage([chat(2)]));
    await act(async () => nearEnd());
    await screen.findByTestId(row(2));
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, "c1", undefined, "c1"]);
  });

  it("a pull while a read of the first page is on its way joins it: one request", async () => {
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByTestId(row(1));

    const pulled = deferred<SupportChatPage>();
    mockApiGet.mockImplementationOnce((() => pulled.promise) as unknown as typeof apiGet);
    await act(async () => pullToRefresh());
    await act(async () => pullToRefresh());
    await act(async () => pulled.resolve(chatsPage([WAITING, chat(1)])));
    await screen.findByTestId(row(0));

    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined]);
  });

  it("a pull that fails over the rows keeps them and says why", async () => {
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByTestId(row(1));

    answers.set(undefined, new ApiError(429, "rate_limited"));
    await act(async () => pullToRefresh());
    await waitFor(() =>
      expect(toast()).toMatchObject({
        message: "Too many tries. Wait a moment and pull again.",
        tone: "danger",
      }),
    );
    expect(rowIds()).toEqual([row(1), row(2)]);
  });

  it("nearing the end while a pull is on its way asks for no page: the pull is not dropped for it", async () => {
    answers.set(undefined, chatsPage([chat(1)], "c1"));
    answers.set("c1", chatsPage([chat(2)]));
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByTestId(row(1));

    const pulled = deferred<SupportChatPage>();
    mockApiGet.mockImplementationOnce((() => pulled.promise) as unknown as typeof apiGet);
    await act(async () => pullToRefresh());
    await act(async () => nearEnd());
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined]);

    await act(async () => pulled.resolve(chatsPage([WAITING, chat(1)], "c1")));
    await screen.findByTestId(row(0));
    // With the pull in, the end asks for the next page as before.
    await act(async () => nearEnd());
    await screen.findByTestId(row(2));
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined, "c1"]);
  });

  it("a pull dropped as the session ends says nothing", async () => {
    const client = newQueryClient();
    await renderWithQuery(<SupportChatsScreen />, client);
    await screen.findByTestId(row(1));

    const pulled = deferred<SupportChatPage>();
    mockApiGet.mockImplementationOnce((() => pulled.promise) as unknown as typeof apiGet);
    await act(async () => pullToRefresh());
    // A sign-out clears the cache, and the read under way goes with it.
    await act(async () => client.clear());

    // The screen is still up in this test (a real sign-out takes it down), so it reads once more.
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined, undefined]);
    expect(toast()).toBeNull();
  });

  it("back in focus, the list is read again: the team may have answered meanwhile", async () => {
    answers.set(undefined, chatsPage([WAITING]));
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByLabelText("Payout question, Waiting for the team, Today");

    answers.set(undefined, chatsPage([OPEN]));
    await act(async () => navigation.setFocused(false));
    await act(async () => navigation.setFocused(true));

    expect(
      await screen.findByLabelText("Payout question, Open, Today, 2 unread messages"),
    ).toBeTruthy();
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined]);
  });
});

describe("SupportChatsScreen: the keyboard", () => {
  // The evidence emulator: the content area under the status bar is 592 dp tall, and the keyboard's
  // top edge is at y 381 on screen. A layout event goes through `persist()` in the avoider.
  const AREA_HEIGHT = 592;
  const KEYBOARD_TOP = 381;
  const AREA = {
    nativeEvent: { layout: { x: 0, y: 0, width: 320, height: AREA_HEIGHT } },
    persist: () => undefined,
  };
  const keyboardAt = (screenY: number): KeyboardEvent => ({
    duration: 0,
    easing: "keyboard",
    startCoordinates: { screenX: 0, screenY: METRICS.frame.height, width: 320, height: 0 },
    endCoordinates: { screenX: 0, screenY, width: 320, height: METRICS.frame.height - screenY },
    isEventFromThisApp: true,
  });
  const avoider = () => screen.getByTestId("support-chats-keyboard-avoider");

  /** RN's keyboard events, captured: the avoider and the list subscribe when they mount. */
  let listeners: { type: KeyboardEventName; listener: (event: KeyboardEvent) => void }[] = [];

  beforeEach(() => {
    listeners = [];
    jest.spyOn(Keyboard, "addListener").mockImplementation((type, listener) => {
      listeners.push({ type, listener: listener as (event: KeyboardEvent) => void });
      return { remove: jest.fn() };
    });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it.each(["android", "ios"] as const)(
    "on %s the list with the form ends at the keyboard's top, not under it",
    async (os) => {
      jest.replaceProperty(Platform, "OS", os);
      await renderWithQuery(<SupportChatsScreen />);
      await screen.findByTestId("support-chat-start");
      // The subject and Start are inside what moves clear of the keyboard.
      expect(within(avoider()).getByTestId("support-chat-subject")).toBeTruthy();
      expect(within(avoider()).getByTestId("support-chat-start-action")).toBeTruthy();

      await act(async () => fireEvent(avoider(), "layout", AREA));
      const shown = os === "ios" ? "keyboardWillShow" : "keyboardDidShow";
      await act(async () =>
        listeners
          .filter((entry) => entry.type === shown)
          .forEach(({ listener }) => listener(keyboardAt(KEYBOARD_TOP))),
      );

      // The area spans y 24 to 616 on screen; without the status-bar offset its padding would
      // stop 24 dp short and the list would end under the keyboard.
      const { paddingBottom } = StyleSheet.flatten(avoider().props.style);
      expect(METRICS.insets.top + AREA_HEIGHT - paddingBottom).toBe(KEYBOARD_TOP);
    },
  );
});

describe("SupportChatsScreen: into a conversation (#741)", () => {
  const push = () => jest.mocked(router.push);
  const to = (n: number) => ({ pathname: "/support/chats/[id]", params: { id: chatId(n) } });
  const started = { ...WAITING, id: chatId(7) };

  beforeEach(() => {
    push().mockClear();
    isFocused.mockReturnValue(true);
    jest.mocked(apiPost).mockReset();
  });

  it("a tap on the one going, or on a past one, opens it over the list", async () => {
    answers.set(undefined, chatsPage([OPEN, chat(1)]));
    await renderWithQuery(<SupportChatsScreen />);
    // A button to assistive technology, with the row's one line.
    const going = await screen.findByRole("button", {
      name: "Payout question, Open, Today, 2 unread messages",
    });
    await fireEvent.press(going);
    expect(push().mock.calls).toEqual([[to(0)]]);

    // The router is idle again once the first one is up.
    await act(async () => navigation.setNavigating(true));
    await act(async () => navigation.setNavigating(false));
    await fireEvent.press(screen.getByRole("button", { name: "Question 1, Closed, Yesterday" }));
    expect(push().mock.calls).toEqual([[to(0)], [to(1)]]);
  });

  it("two taps in a row open one screen", async () => {
    await renderWithQuery(<SupportChatsScreen />);
    const past = await screen.findByTestId(row(1));
    await fireEvent.press(past);
    await fireEvent.press(past);
    expect(push()).toHaveBeenCalledTimes(1);
  });

  it("a conversation that starts opens on its waiting screen", async () => {
    answers.set(undefined, chatsPage([]));
    jest.mocked(apiPost).mockResolvedValue(started as never);
    await renderWithQuery(<SupportChatsScreen />);
    await fireEvent.changeText(await screen.findByTestId("support-chat-subject"), "Payouts");
    await fireEvent.press(screen.getByTestId("support-chat-start-action"));
    await waitFor(() => expect(push().mock.calls).toEqual([[to(7)]]));
  });

  it.each(["the next page", "a pull"])(
    "%s asked before the start lands after it: the started one stays, and no form comes back",
    async (kind) => {
      answers.set(undefined, chatsPage([chat(1)], "2"));
      const post = deferred<SupportChat>();
      jest.mocked(apiPost).mockImplementation((() => post.promise) as unknown as typeof apiPost);
      await renderWithQuery(<SupportChatsScreen />);
      await fireEvent.changeText(await screen.findByTestId("support-chat-subject"), "Payouts");
      const slow = deferred<SupportChatPage>();
      mockApiGet.mockImplementation((() => slow.promise) as unknown as typeof apiGet);
      await act(async () => (kind === "a pull" ? pullToRefresh() : void nearEnd()));
      await fireEvent.press(screen.getByTestId("support-chat-start-action"));
      await act(async () => post.resolve(started));
      expect(await screen.findByTestId(row(7))).toBeTruthy();

      await act(async () => slow.resolve(chatsPage([chat(kind === "a pull" ? 1 : 2)])));
      await act(async () => jest.advanceTimersByTime(400));
      expect(screen.getByTestId(row(7))).toBeTruthy();
      expect(screen.queryByTestId("support-chat-start")).toBeNull();
      expect(toast()).toBeNull();
    },
  );

  it.each([
    ["open", "Payout question, Open, Today, 2 unread messages"],
    ["closed", "Payout question, Closed, Today, 2 unread messages"],
  ] as const)(
    "the start answers after the list told that it is %s: the list's word stays",
    async (status, label) => {
      const post = deferred<SupportChat>();
      jest.mocked(apiPost).mockImplementation((() => post.promise) as unknown as typeof apiPost);
      const client = newQueryClient();
      await renderWithQuery(<SupportChatsScreen />, client);
      await fireEvent.changeText(await screen.findByTestId("support-chat-subject"), "Payouts");
      await fireEvent.press(screen.getByTestId("support-chat-start-action"));
      answers.set(undefined, chatsPage([{ ...OPEN, id: chatId(7), status }, chat(1)]));
      await act(async () => pullToRefresh());
      expect(await screen.findByLabelText(label)).toBeTruthy();

      await act(async () => post.resolve(started));
      await waitFor(() => expect(push().mock.calls).toEqual([[to(7)]]));
      expect(screen.getByLabelText(label)).toBeTruthy();
      expect(rowIds()).toEqual([row(7), row(1)]);
      expect(unreadTotal(client.getQueryData(supportChatsQueryKey(1)))).toBe(2);
    },
  );

  it("one already going, started elsewhere (409): that one opens", async () => {
    answers.set(undefined, chatsPage([]));
    jest.mocked(apiPost).mockImplementation((async () => {
      // The list read after the refusal holds it.
      answers.set(undefined, chatsPage([OPEN]));
      throw new ApiError(409, "support_chat_active");
    }) as unknown as typeof apiPost);
    await renderWithQuery(<SupportChatsScreen />);
    await fireEvent.changeText(await screen.findByTestId("support-chat-subject"), "Payouts");
    await fireEvent.press(screen.getByTestId("support-chat-start-action"));
    await waitFor(() => expect(push().mock.calls).toEqual([[to(0)]]));
  });

  it("a start that fails opens nothing", async () => {
    answers.set(undefined, chatsPage([]));
    jest.mocked(apiPost).mockRejectedValue(new ApiError(429, "rate_limited"));
    await renderWithQuery(<SupportChatsScreen />);
    await fireEvent.changeText(await screen.findByTestId("support-chat-subject"), "Payouts");
    await fireEvent.press(screen.getByTestId("support-chat-start-action"));
    await waitFor(() => expect(toast()).not.toBeNull());
    expect(push()).not.toHaveBeenCalled();
  });

  it("not when the pro has left the list meanwhile", async () => {
    answers.set(undefined, chatsPage([]));
    const answer = deferred<unknown>();
    jest.mocked(apiPost).mockReturnValue(answer.promise as never);
    await renderWithQuery(<SupportChatsScreen />);
    await fireEvent.changeText(await screen.findByTestId("support-chat-subject"), "Payouts");
    await fireEvent.press(screen.getByTestId("support-chat-start-action"));
    isFocused.mockReturnValue(false);
    await act(async () => answer.resolve(started));
    // It is in the list all the same.
    expect(await screen.findByTestId(row(7))).toBeTruthy();
    expect(push()).not.toHaveBeenCalled();
  });

  it("asked for the form (`start`): the list goes up to it, once", async () => {
    const scrollToOffset = jest
      .spyOn(FlatList.prototype, "scrollToOffset")
      .mockImplementation(() => undefined);
    navigation.setParams({ start: "1" });
    const cleared = jest.spyOn(navigation, "setParams");
    await renderWithQuery(<SupportChatsScreen />);
    await screen.findByTestId("support-chat-start");
    expect(scrollToOffset.mock.calls).toEqual([[{ offset: 0, animated: false }]]);
    expect(cleared.mock.calls).toEqual([[{ start: undefined }]]);
    scrollToOffset.mockRestore();
    cleared.mockRestore();
  });
});
