import { inspect } from "node:util";

import openapi from "../../../../../../packages/shared/openapi.json";
import i18n from "@/i18n";

import { InfiniteQueryObserver, QueryClientProvider } from "@tanstack/react-query";
import { router, Slot, Stack, useLocalSearchParams, type Href } from "expo-router";
import { act, fireEvent, renderRouter, screen, waitFor } from "expo-router/testing-library";
import { createElement, type ReactElement } from "react";
import { AccessibilityInfo, AppState, Text } from "react-native";
import * as Reanimated from "react-native-reanimated";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { ApiError, apiGet, apiPost, NetworkError, useSession } from "@/api";
import { dismissToast, toastStore } from "@/components/ui/toast";
import { chatQueryKey } from "@/features/chat/api";
import { chatConfig, MESSAGE_MAX_LENGTH } from "@/features/chat/config";

import { deferred } from "../../../api/__tests__/helpers";
import {
  supportChatsQueryKey,
  supportChatsQueryOptions,
  unreadTotal,
  type SupportChat,
} from "../api";
import { SupportChatScreen } from "../SupportChatScreen";
import {
  supportThreadQueryKey,
  supportThreadQueryOptions,
  type SupportMessage,
  type SupportThread,
} from "../thread";
import {
  chat,
  chatId,
  chatsPage,
  freezeClock,
  METRICS,
  newQueryClient,
  NOW,
  OPEN,
  signedIn,
  supportMessage,
  threadPage,
  WAITING,
  type ThreadAnswer,
} from "./helpers";

jest.mock("@/api", () => jest.requireActual("./helpers").apiMock());
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);
jest.mock("expo-haptics", () => ({
  impactAsync: jest.fn(() => Promise.resolve()),
  ImpactFeedbackStyle: { Light: "light" },
}));

type Options = {
  generation?: number;
  params?: object;
  query?: { cursor?: string; after?: string };
};

const ID = chatId(0);
const LIST = "/support/chats";
const URL = `${LIST}/${ID}`;
const MESSAGES = "/v1/support/chats/{chat_id}/messages";
const READ = "/v1/support/chats/{chat_id}/read";
const CLOSED = chat(0, { subject: "Payout question" });
const HIDDEN = { includeHiddenElements: true };
const NOT_SENT = "Not sent. Tap to try again.";
const TOO_FAST = "You're sending messages too fast. Wait a moment, then try again.";

// What the API answers, per test.
const api = {
  read: (_query: Options["query"]): Promise<ThreadAnswer> => Promise.resolve(threadPage(OPEN)),
  send: (body: string): Promise<SupportMessage> =>
    Promise.resolve(supportMessage(900, { sender: "me", body, created_at: at(0) })),
  mark: (_upTo: string): Promise<{ unread_count: number }> => Promise.resolve({ unread_count: 0 }),
};
const at = (ms: number) => new Date(NOW + ms).toISOString();

const reads = () =>
  (jest.mocked(apiGet).mock.calls as unknown as [string, Options][])
    .filter(([path]) => path === MESSAGES)
    .map(([, options]) => options.query);
const posts = (path: string) =>
  (jest.mocked(apiPost).mock.calls as unknown as [string, object, Options][])
    .filter(([called]) => called === path)
    .map(([, body]) => body);
const said = () =>
  jest
    .mocked(AccessibilityInfo.announceForAccessibilityWithOptions)
    .mock.calls.map(([words]) => words);

const ORIGINAL_STATE = Object.getOwnPropertyDescriptor(AppState, "currentState");
/** The app goes to the background or comes back, as every listener hears it. */
const setAppState = (state: "active" | "background") =>
  act(async () => {
    Object.defineProperty(AppState, "currentState", { configurable: true, get: () => state });
    jest
      .mocked(AppState.addEventListener)
      .mock.calls.forEach(([event, listener]) => event === "change" && listener(state));
  });

/** One poll later. */
const nextPoll = () => act(async () => jest.advanceTimersByTime(chatConfig.pollMs));

let client = newQueryClient();
const underProviders = (navigator: () => ReactElement) =>
  function Root() {
    return createElement(
      SafeAreaProvider,
      { initialMetrics: METRICS },
      createElement(QueryClientProvider, { client }, navigator()),
    );
  };
const Root = underProviders(() => <Slot />);
/** As in the app: a screen pushed over another leaves it mounted. */
const StackRoot = underProviders(() => <Stack screenOptions={{ headerShown: false }} />);
function ListStub() {
  const { start } = useLocalSearchParams<{ start?: string }>();
  return <Text>{`conversations ${start ?? "-"}`}</Text>;
}
const open = (initialUrl = URL, layout = Root) =>
  renderRouter(
    {
      _layout: layout,
      index: () => <Text>home</Text>,
      "support/chats/index": ListStub,
      "support/chats/[id]": SupportChatScreen,
    },
    { initialUrl },
  );

/** What the list reports once these messages are on screen (no layout runs under Jest). */
const see = (...shown: SupportMessage[]) =>
  act(async () => {
    type Pair = { onViewableItemsChanged: (info: object) => void };
    const pairs = screen.getByTestId("chat-list").props.viewabilityConfigCallbackPairs as Pair[];
    const viewableItems = shown.map((message, index) => ({
      item: { kind: "message", key: message.id, message },
      key: message.id,
      index,
      isViewable: true,
    }));
    pairs.forEach((pair) => pair.onViewableItemsChanged({ viewableItems, changed: viewableItems }));
  });

async function type(text: string) {
  await act(async () => fireEvent.changeText(screen.getByTestId("chat-input"), text));
}
async function send(text: string) {
  await type(text);
  await act(async () => fireEvent.press(screen.getByTestId("chat-send")));
}

/** Two presses the screen has not redrawn between. */
const pressTwice = (target: () => Parameters<typeof fireEvent.press>[0]) =>
  act(async () => {
    await fireEvent.press(target());
    await fireEvent.press(target());
  });
/** What the list does when it is scrolled near its top (its end, the list being upside down). */
const reachTop = () =>
  act(async () => {
    (screen.getByTestId("chat-list").props.onEndReached as (info: object) => void)({});
  });

/** An open conversation on screen, with the team's hello. */
const HELLO = supportMessage(5, { body: "Hello, how can we help?" });
async function openThread(items = [HELLO], overrides: Partial<ThreadAnswer> = {}) {
  api.read = (query) =>
    Promise.resolve(query?.after ? threadPage(OPEN) : threadPage(OPEN, items, overrides));
  const result = await open();
  await screen.findByTestId("chat-list");
  return result;
}

beforeEach(() => {
  jest.clearAllMocks();
  freezeClock();
  client = newQueryClient();
  jest.mocked(useSession).mockReturnValue(signedIn({ role: "pro" }));
  jest
    .spyOn(AccessibilityInfo, "announceForAccessibilityWithOptions")
    .mockImplementation(() => undefined);
  // The skeleton's pulse and the waiting mark's breath never settle under fake timers.
  jest.spyOn(Reanimated, "useReducedMotion").mockReturnValue(true);
  api.read = () => Promise.resolve(threadPage(OPEN, [HELLO]));
  api.send = (body) =>
    Promise.resolve(supportMessage(900, { sender: "me", body, created_at: at(0) }));
  api.mark = () => Promise.resolve({ unread_count: 0 });
  jest
    .mocked(apiGet)
    .mockImplementation(((path: string, options: Options) =>
      path === MESSAGES
        ? api.read(options.query)
        : Promise.reject(new Error(`unexpected GET ${path}`))) as unknown as typeof apiGet);
  jest
    .mocked(apiPost)
    .mockImplementation(((path: string, body: { body: string; up_to: string }) =>
      path === MESSAGES
        ? api.send(body.body)
        : path === READ
          ? api.mark(body.up_to)
          : Promise.reject(new Error(`unexpected POST ${path}`))) as unknown as typeof apiPost);
});

afterEach(async () => {
  dismissToast();
  if (ORIGINAL_STATE) Object.defineProperty(AppState, "currentState", ORIGINAL_STATE);
  await act(async () => i18n.changeLanguage("en"));
});

describe("waiting for the team", () => {
  beforeEach(() => {
    api.read = () => Promise.resolve(threadPage(WAITING));
  });

  it("a full-screen wait: what for, when the pro can write, and no composer", async () => {
    await open();
    expect(await screen.findByTestId("support-chat-waiting")).toBeTruthy();

    expect(screen.getByText("Waiting for the team")).toBeTruthy();
    expect(screen.getByText("You can write as soon as someone on the team joins.")).toBeTruthy();
    expect(
      screen.getByText("You can leave this screen: the conversation stays in Live chat."),
    ).toBeTruthy();
    // Its subject on the bar.
    expect(screen.getByTestId("support-chat-subject-title")).toHaveTextContent("Payout question");
    expect(screen.queryByTestId("chat-composer")).toBeNull();
    expect(screen.queryByTestId("chat-list")).toBeNull();
    expect(screen.queryByTestId("support-chat-closed")).toBeNull();
    expect(posts(READ)).toEqual([]);
  });

  it("the team's first message turns it into the conversation, with nothing to tap", async () => {
    await open();
    await screen.findByTestId("support-chat-waiting");
    const accepted = deferred<ThreadAnswer>();
    api.read = () => accepted.promise;
    await nextPoll();
    // Nothing held yet: every look asks for the newest page.
    expect(reads()).toEqual([undefined, undefined]);
    expect(screen.getByTestId("support-chat-waiting")).toBeTruthy();

    await act(async () => accepted.resolve(threadPage(OPEN, [HELLO])));
    expect(await screen.findByText("Hello, how can we help?")).toBeTruthy();
    expect(screen.queryByTestId("support-chat-waiting")).toBeNull();
    expect(screen.getByTestId("chat-composer")).toBeTruthy();
    expect(said()).toEqual(["The team joined the conversation"]);
  });

  it("a look that gets no answer says so and keeps waiting; the next answer takes it away", async () => {
    await open();
    await screen.findByTestId("support-chat-waiting");
    expect(screen.queryByTestId("support-chat-waiting-offline")).toBeNull();

    api.read = () => Promise.reject(new NetworkError(false));
    await nextPoll();
    expect(await screen.findByTestId("support-chat-waiting-offline")).toHaveTextContent(
      "No connection. This screen updates when it's back.",
    );
    expect(screen.getByText("Waiting for the team")).toBeTruthy();

    api.read = () => Promise.resolve(threadPage(WAITING));
    await nextPoll();
    await waitFor(() => expect(screen.queryByTestId("support-chat-waiting-offline")).toBeNull());
  });

  it("asks only while the screen is up and the app in front", async () => {
    await open();
    await screen.findByTestId("support-chat-waiting");
    await nextPoll();
    expect(reads()).toHaveLength(2);

    await setAppState("background");
    await nextPoll();
    await nextPoll();
    expect(reads()).toHaveLength(2);

    // Back in front: asked at once, then again each poll.
    await setAppState("active");
    expect(reads()).toHaveLength(3);
    await nextPoll();
    expect(reads()).toHaveLength(4);
  });
});

describe("open", () => {
  it("the team's and my bubbles with their times, and no receipt on mine", async () => {
    const mine = supportMessage(3, { sender: "me", body: "My payout is late" });
    await openThread([mine, HELLO]);

    expect(screen.getByLabelText(/^The team, .+: Hello, how can we help\?$/)).toBeTruthy();
    // Nothing after the text: no "Sent", no "Seen".
    expect(screen.getByLabelText(/^You, .+: My payout is late$/)).toBeTruthy();
    expect(screen.getAllByTestId("chat-time")).toHaveLength(2);
    expect(screen.queryByTestId("chat-receipt", HIDDEN)).toBeNull();
    expect(screen.getByText("This is the start of your conversation with the team.")).toBeTruthy();
    expect(screen.getByTestId("chat-input").props.placeholder).toBe("Message the team");
  });

  it("polls only for what is new, and shows it", async () => {
    await openThread();
    const next = supportMessage(1, { body: "Which payout is it?" });
    api.read = () => Promise.resolve(threadPage(OPEN, [next]));
    await nextPoll();

    expect(await screen.findByText("Which payout is it?")).toBeTruthy();
    expect(screen.getByText("Hello, how can we help?")).toBeTruthy();
    expect(reads()).toEqual([undefined, { after: `at-${HELLO.id}` }]);
  });

  it("catching up over several pages: the last one says where it stands", async () => {
    await openThread();
    const [second, third] = [supportMessage(3), supportMessage(2)];
    api.read = (query) =>
      Promise.resolve(
        query?.after === `at-${second.id}`
          ? threadPage(CLOSED, [third])
          : threadPage(OPEN, [second], { more_after: true }),
      );
    await nextPoll();

    expect(await screen.findByTestId("support-chat-closed")).toBeTruthy();
    expect(screen.getByText("Message 3")).toBeTruthy();
    expect(screen.getByText("Message 2")).toBeTruthy();
  });

  it("older messages come through the cursor, and the conversation stays open", async () => {
    await openThread([HELLO], { next_cursor: "older" });
    const first = supportMessage(50, { body: "The very first one" });
    api.read = (query) =>
      Promise.resolve(threadPage(OPEN, query?.cursor ? [first] : [], { newest_cursor: null }));
    await act(async () => {
      (screen.getByTestId("chat-list").props.onEndReached as (info: object) => void)({});
    });

    expect(await screen.findByText("The very first one")).toBeTruthy();
    expect(reads()).toEqual([undefined, { cursor: "older" }]);
    expect(screen.getByTestId("chat-composer")).toBeTruthy();
    expect(screen.getByText("This is the start of your conversation with the team.")).toBeTruthy();
  });

  it("marks read up to the newest message on screen, never one still below it", async () => {
    const newer = supportMessage(1);
    api.mark = (upTo) => Promise.resolve({ unread_count: upTo === newer.id ? 0 : 1 });
    await openThread([newer, HELLO]);
    await see(HELLO);
    await waitFor(() => expect(posts(READ)).toEqual([{ up_to: HELLO.id }]));

    await see(newer, HELLO);
    await waitFor(() => expect(posts(READ)).toEqual([{ up_to: HELLO.id }, { up_to: newer.id }]));
  });

  it("a send shows at once with its clock, then as stored, and is said", async () => {
    await openThread();
    const stored = deferred<SupportMessage>();
    api.send = () => stored.promise;
    await send("  It is late  ");

    expect(posts(MESSAGES)).toEqual([{ body: "It is late" }]);
    expect(screen.getByLabelText("You, sending: It is late")).toBeTruthy();
    expect(screen.getByTestId("chat-receipt", HIDDEN)).toBeTruthy();

    const mine = supportMessage(900, { sender: "me", body: "It is late", created_at: at(0) });
    await act(async () => stored.resolve(mine));
    expect(await screen.findByTestId(`chat-message-${mine.id}`)).toBeTruthy();
    expect(screen.queryByTestId("chat-receipt", HIDDEN)).toBeNull();
    expect(said()).toEqual(["Message sent"]);
    // The conversation is still the open one it was.
    expect(screen.getByTestId("chat-composer")).toBeTruthy();
    expect(client.getQueryData<SupportThread>(supportThreadQueryKey(ID, 1))?.chat).toEqual(OPEN);
  });

  it("closed meanwhile (409): the text stays as not sent and the screen shows it closed", async () => {
    await openThread();
    api.send = () => Promise.reject(new ApiError(409, "support_chat_closed"));
    api.read = () => Promise.resolve(threadPage(CLOSED));
    await send("One more thing");

    expect(await screen.findByTestId("support-chat-closed")).toBeTruthy();
    expect(screen.queryByTestId("chat-composer")).toBeNull();
    expect(screen.getByLabelText("You, not sent: One more thing")).toBeTruthy();
    expect(screen.getByTestId("chat-pending-status")).toHaveTextContent("Not sent");
    expect(screen.getByText("Hello, how can we help?")).toBeTruthy();
    // Asked at once, not at the next poll (no time has passed).
    expect(reads()).toEqual([undefined, { after: `at-${HELLO.id}` }]);
    expect(said()).toEqual(["Message not sent", "The team closed this conversation"]);
  });

  it("not accepted after all (409): the screen goes back to waiting", async () => {
    await openThread();
    api.send = () => Promise.reject(new ApiError(409, "support_chat_not_accepted"));
    api.read = () => Promise.resolve(threadPage(WAITING));
    await send("Hello?");

    expect(await screen.findByTestId("support-chat-waiting")).toBeTruthy();
    expect(screen.queryByTestId("chat-composer")).toBeNull();
    expect(said()).toEqual(["Message not sent"]);
  });

  it("too fast (429): a toast says why, and the bubble can be tried again", async () => {
    await openThread();
    api.send = () => Promise.reject(new ApiError(429, "rate_limited"));
    await send("Fast");

    expect(await screen.findByText(NOT_SENT)).toBeTruthy();
    expect(toastStore.getState().current).toMatchObject({ message: TOO_FAST, tone: "danger" });
    expect(screen.queryByTestId("chat-too-fast")).toBeNull();
    // The toast speaks for itself: nothing is said twice.
    expect(said()).toEqual([]);

    api.send = (body) =>
      Promise.resolve(supportMessage(900, { sender: "me", body, created_at: at(0) }));
    await act(async () => fireEvent.press(screen.getByLabelText("You, not sent: Fast")));
    await waitFor(() => expect(screen.queryByText(NOT_SENT)).toBeNull());
    expect(posts(MESSAGES)).toEqual([{ body: "Fast" }, { body: "Fast" }]);
  });

  it("refused (422): not sent, said under the bubble, with nothing to try again", async () => {
    await openThread();
    api.send = () => Promise.reject(new ApiError(422, "validation_error"));
    await send("Odd text");

    expect(await screen.findByTestId("chat-pending-status")).toHaveTextContent("Not sent");
    expect(screen.queryByText(NOT_SENT)).toBeNull();
    expect(toastStore.getState().current).toBeNull();
    expect(screen.getByTestId("chat-composer")).toBeTruthy();
    expect(reads()).toEqual([undefined]);
  });
});

describe("closed", () => {
  const LAST = supportMessage(1, { body: "All sorted. Closing this now." });
  beforeEach(() => {
    api.read = () => Promise.resolve(threadPage(CLOSED, [LAST, HELLO]));
  });

  it("read-only: the messages, that the team closed it, and no composer", async () => {
    await open();
    expect(await screen.findByTestId("support-chat-closed")).toBeTruthy();

    expect(screen.getByText("The team closed this conversation")).toBeTruthy();
    expect(screen.getByText("All sorted. Closing this now.")).toBeTruthy();
    expect(screen.queryByTestId("chat-composer")).toBeNull();
    // It was closed before the pro came: nothing changed under them.
    expect(said()).toEqual([]);
  });

  it("closed is final: no poll, and nothing asked on the way back to it", async () => {
    await open();
    await screen.findByTestId("support-chat-closed");
    await nextPoll();
    await nextPoll();
    await setAppState("background");
    await setAppState("active");
    await nextPoll();
    expect(reads()).toEqual([undefined]);
  });

  it.each([
    ["joined", threadPage(OPEN, [HELLO]), "The team joined the conversation"],
    ["closed", threadPage(CLOSED, [LAST]), "The team closed this conversation"],
  ])(
    "open twice, one over the other: that the team %s is said once",
    async (_what, page, words) => {
      api.read = () => Promise.resolve(threadPage(WAITING));
      await open(URL, StackRoot);
      await screen.findByTestId("support-chat-waiting");
      await act(async () => router.push(URL as Href));
      await waitFor(() =>
        expect(screen.getAllByTestId("support-chat-waiting", HIDDEN)).toHaveLength(2),
      );

      api.read = () => Promise.resolve(page);
      await nextPoll();
      // Both show it...
      await waitFor(() =>
        expect(screen.queryAllByTestId("support-chat-waiting", HIDDEN)).toEqual([]),
      );
      await waitFor(() => expect(said()).toEqual([words]));

      // ...and the one under it says nothing when the pro comes back to it either.
      await act(async () => router.back());
      await nextPoll();
      expect(said()).toEqual([words]);
    },
  );

  it("the team closes it on screen: the composer goes, and it is said", async () => {
    await openThread();
    api.read = () => Promise.resolve(threadPage(CLOSED, [LAST]));
    await nextPoll();

    expect(await screen.findByTestId("support-chat-closed")).toBeTruthy();
    expect(screen.queryByTestId("chat-composer")).toBeNull();
    expect(said()).toEqual(["The team closed this conversation"]);
  });

  it("a message that did not go before the team closed it can no longer be tried again", async () => {
    await openThread();
    api.send = () => Promise.reject(new NetworkError(false));
    await send("Are you there?");
    expect(await screen.findByText(NOT_SENT)).toBeTruthy();

    api.read = () => Promise.resolve(threadPage(CLOSED));
    await nextPoll();
    await screen.findByTestId("support-chat-closed");
    expect(screen.getByTestId("chat-pending-status")).toHaveTextContent(/^Not sent$/);
    await act(async () => fireEvent.press(screen.getByLabelText("You, not sent: Are you there?")));
    expect(posts(MESSAGES)).toHaveLength(1);
  });

  it("still marks the last message read", async () => {
    api.read = () => Promise.resolve(threadPage({ ...CLOSED, unread_count: 1 }, [LAST, HELLO]));
    await open();
    await screen.findByTestId("chat-list");
    await see(LAST, HELLO);
    await waitFor(() => expect(posts(READ)).toEqual([{ up_to: LAST.id }]));
  });

  it("Start a new conversation goes to the conversations, the form in view", async () => {
    const result = await open(LIST);
    await act(async () => router.push(URL as Href));
    await fireEvent.press(await screen.findByTestId("support-chat-start-new"));

    expect(await screen.findByText("conversations 1")).toBeTruthy();
    expect(result.getPathname()).toBe(LIST);
  });

  it("offers no start while another conversation is going: there is one at a time", async () => {
    const going = chat(1, { status: "requested", closed_at: null });
    client.setQueryData(supportChatsQueryKey(1), {
      pages: [chatsPage([going, CLOSED])],
      pageParams: [undefined],
    });
    await open();
    expect(await screen.findByText("The team closed this conversation")).toBeTruthy();
    expect(screen.queryByTestId("support-chat-start-new")).toBeNull();
  });
});

describe("one press, one message (#886 round 2)", () => {
  const storedAs = (n: number, body: string) =>
    supportMessage(n, { sender: "me", body, created_at: at(n) });

  it("Send pressed twice before the screen redraws sends once; the same words can go again", async () => {
    const first = deferred<SupportMessage>();
    api.send = () => first.promise;
    await openThread();
    await type("Same words");
    await pressTwice(() => screen.getByTestId("chat-send"));
    expect(screen.getAllByText("Same words")).toHaveLength(1);

    await act(async () => first.resolve(storedAs(901, "Same words")));
    await waitFor(() => expect(said()).toEqual(["Message sent"]));
    expect(posts(MESSAGES)).toEqual([{ body: "Same words" }]);

    // Typed again on purpose, the same words are another message.
    api.send = (body) => Promise.resolve(storedAs(902, body));
    await send("Same words");
    await waitFor(() => expect(said()).toEqual(["Message sent", "Message sent"]));
    expect(posts(MESSAGES)).toEqual([{ body: "Same words" }, { body: "Same words" }]);
    expect(screen.getAllByText("Same words")).toHaveLength(2);
  });

  it("a message not sent, tapped twice, is tried once; failed again, a tap tries again", async () => {
    await openThread();
    api.send = () => Promise.reject(new NetworkError(false));
    await send("Are you there?");
    await screen.findByText(NOT_SENT);
    const bubble = () => screen.getByLabelText("You, not sent: Are you there?");

    const retried = deferred<SupportMessage>();
    api.send = () => retried.promise;
    await pressTwice(bubble);
    await act(async () => retried.reject(new NetworkError(false)));
    await waitFor(() => expect(said()).toEqual(["Message not sent", "Message not sent"]));
    expect(posts(MESSAGES)).toHaveLength(2);

    api.send = (body) => Promise.resolve(storedAs(903, body));
    await waitFor(() => expect(bubble()).toBeTruthy());
    await act(async () => fireEvent.press(bubble()));
    await waitFor(() => expect(said().at(-1)).toBe("Message sent"));
    expect(posts(MESSAGES)).toHaveLength(3);
    expect(screen.getAllByText("Are you there?")).toHaveLength(1);
  });
});

describe("gone stays gone (#886 round 2)", () => {
  type Late = { answer: () => void; fail: () => void };
  const lateFor = <T,>(value: T): [Promise<T>, Late] => {
    const { promise, resolve, reject } = deferred<T>();
    return [
      promise,
      { answer: () => resolve(value), fail: () => reject(new ApiError(404, "not_found")) },
    ];
  };
  /** Each asks something while the conversation is open; its answer comes when the test says. */
  const asks: [string, () => Promise<Late>][] = [
    [
      "a read mark",
      async () => {
        const [answer, late] = lateFor({ unread_count: 0 });
        api.mark = () => answer;
        await openThread();
        await see(HELLO);
        await waitFor(() => expect(posts(READ)).toHaveLength(1));
        return late;
      },
    ],
    [
      "an older page",
      async () => {
        const [answer, late] = lateFor(threadPage(OPEN, [supportMessage(48)]));
        await openThread([HELLO], { next_cursor: "older" });
        api.read = () => answer;
        await reachTop();
        return late;
      },
    ],
    [
      "an older page that says closed",
      async () => {
        const [answer, late] = lateFor(threadPage(CLOSED, [supportMessage(48)]));
        await openThread([HELLO], { next_cursor: "older" });
        api.read = () => answer;
        await reachTop();
        return late;
      },
    ],
    [
      "a send",
      async () => {
        const [answer, late] = lateFor(supportMessage(0, { sender: "me", body: "On its way" }));
        api.send = () => answer;
        await openThread();
        await send("On its way");
        return late;
      },
    ],
  ];

  it.each(
    asks.flatMap(([name, ask]) =>
      (["answer", "fail"] as const).map((how) => [name, how, ask] as const),
    ),
  )(
    "%s that lands after the 404 (%s) brings nothing back and asks nothing",
    async (_name, how, ask) => {
      const late = await ask();
      api.read = () => Promise.reject(new ApiError(404, "not_found"));
      await nextPoll();
      await screen.findByTestId("support-chat-gone");
      const asked = reads().length;
      const marked = posts(READ).length;

      // Were it asked again, the answer would never come: only what the late one does shows.
      api.read = () => deferred<ThreadAnswer>().promise;
      const isStillGone = () => {
        expect(screen.getByTestId("support-chat-gone")).toBeTruthy();
        expect(screen.queryByTestId("chat-list")).toBeNull();
        expect(screen.queryByText(HELLO.body)).toBeNull();
        expect(screen.queryByTestId("chat-composer")).toBeNull();
        expect(screen.queryByTestId("support-chat-closed")).toBeNull();
        expect(reads()).toHaveLength(asked);
      };
      await act(async () => late[how]());
      await nextPoll();
      isStillGone();
      await setAppState("background");
      await setAppState("active");
      await nextPoll();
      isStillGone();
      expect(posts(READ)).toHaveLength(marked);
    },
  );
});

describe("a read that fails after the 404 (#886 round 2)", () => {
  const FAILURES: [string, Error][] = [
    ["no connection", new NetworkError(false)],
    ["a server error (502)", new ApiError(502, "bad_gateway")],
    ["too many reads (429)", new ApiError(429, "rate_limited")],
  ];
  const stillGone = async () => {
    expect(await screen.findByTestId("support-chat-gone")).toBeTruthy();
    expect(screen.queryByText(HELLO.body)).toBeNull();
    expect(screen.queryByTestId("chat-composer")).toBeNull();
  };
  /** The conversation was open, a poll found it gone, and the pro went back to the list. */
  async function goneAndLeft() {
    await open(LIST);
    api.read = () => Promise.resolve(threadPage(OPEN, [HELLO]));
    await act(async () => router.push(URL as Href));
    await screen.findByTestId("chat-list");
    api.read = () => Promise.reject(new ApiError(404, "not_found"));
    await nextPoll();
    await fireEvent.press(await screen.findByTestId("support-chat-gone-action"));
    await screen.findByText("conversations -");
  }

  it.each(FAILURES)("reopened with %s, it is still gone and nothing polls", async (_, failure) => {
    await goneAndLeft();
    api.read = () => Promise.reject(failure);
    await act(async () => router.push(URL as Href));
    await stillGone();
    expect(reads()).toHaveLength(3);

    await nextPoll();
    await stillGone();
    expect(reads()).toHaveLength(3);
  });

  it("reopened with an answer, it is a conversation again", async () => {
    await goneAndLeft();
    api.read = () => Promise.resolve(threadPage(OPEN));
    await act(async () => router.push(URL as Href));

    expect(await screen.findByTestId("chat-composer")).toBeTruthy();
    expect(screen.getByText(HELLO.body)).toBeTruthy();
    expect(screen.queryByTestId("support-chat-gone")).toBeNull();
  });

  it("a send answered while it is reopened leaves that read to say whether it is back", async () => {
    const sent = deferred<SupportMessage>();
    api.send = () => sent.promise;
    await open(LIST);
    api.read = () => Promise.resolve(threadPage(OPEN, [HELLO]));
    await act(async () => router.push(URL as Href));
    await screen.findByTestId("chat-list");
    await send("On its way");
    api.read = () => Promise.reject(new ApiError(404, "not_found"));
    await nextPoll();
    await fireEvent.press(await screen.findByTestId("support-chat-gone-action"));
    await screen.findByText("conversations -");

    const reopened = deferred<ThreadAnswer>();
    api.read = () => reopened.promise;
    await act(async () => router.push(URL as Href));
    await stillGone();
    await act(async () => sent.resolve(supportMessage(0, { sender: "me", body: "On its way" })));
    await act(async () => reopened.resolve(threadPage(OPEN)));

    expect(await screen.findByTestId("chat-composer")).toBeTruthy();
    expect(screen.queryByTestId("support-chat-gone")).toBeNull();
  });

  it("gone on its first answer, then reopened offline: nothing to bring back, and it asks", async () => {
    await open(LIST);
    api.read = () => Promise.reject(new ApiError(404, "not_found"));
    await act(async () => router.push(URL as Href));
    await fireEvent.press(await screen.findByTestId("support-chat-gone-action"));
    await screen.findByText("conversations -");

    api.read = () => Promise.reject(new NetworkError(false));
    await act(async () => router.push(URL as Href));
    expect(await screen.findByTestId("support-chat-error")).toBeTruthy();
    expect(screen.queryByTestId("chat-list")).toBeNull();
    expect(screen.queryByTestId("chat-composer")).toBeNull();

    api.read = () => Promise.reject(new ApiError(404, "not_found"));
    await nextPoll();
    await stillGone();
  });

  it("a push for it, tapped with no connection, does not bring it back", async () => {
    await openThread();
    api.read = () => Promise.reject(new ApiError(404, "not_found"));
    await nextPoll();
    await stillGone();
    const asked = reads().length;

    // The push's own check of the conversation (`deepLinks`), on the same key.
    api.read = () => Promise.reject(new NetworkError(false));
    await act(async () => {
      await expect(
        client.fetchQuery(supportThreadQueryOptions(client, ID, 1)),
      ).rejects.toMatchObject({ status: 404 });
    });
    await nextPoll();
    await stillGone();
    expect(reads()).toHaveLength(asked + 1);
  });

  it("a send refused (409) as the 404 lands asks nothing, before the screen redraws too", async () => {
    await openThread();
    const refusal = deferred<SupportMessage>();
    api.send = () => refusal.promise;
    await send("On its way");
    const poll = deferred<ThreadAnswer>();
    api.read = () => poll.promise;
    await nextPoll();
    const asked = reads().length;

    const status = () => client.getQueryState(supportThreadQueryKey(ID, 1))?.status;
    await act(async () => {
      poll.reject(new ApiError(404, "not_found"));
      // The query holds the 404 a few turns later; its observers hear it on the next timer.
      for (let turn = 0; turn < 50 && status() !== "error"; turn += 1) await Promise.resolve();
      expect(status()).toBe("error");
      refusal.reject(new ApiError(409, "support_chat_closed"));
    });
    await stillGone();
    await nextPoll();
    expect(reads()).toHaveLength(asked);
  });
});

describe("closed, told by an older page (#886 round 2)", () => {
  const LAST = supportMessage(1, { body: "All sorted. Closing this now." });
  const OLDER = supportMessage(48);
  const DAY = 24 * 60 * 60_000;

  /** The conversation open on screen, its older page on its way. */
  async function askingOlder(first: Partial<ThreadAnswer> = {}) {
    await openThread([HELLO], { next_cursor: "older", ...first });
    const older = deferred<ThreadAnswer>();
    const poll = deferred<ThreadAnswer>();
    api.read = (query) => (query?.cursor ? older.promise : poll.promise);
    await reachTop();
    expect(reads().at(-1)).toEqual({ cursor: "older" });
    return { older, poll };
  }
  const isReadOnly = async () => {
    expect(await screen.findByTestId("support-chat-closed")).toBeTruthy();
    expect(screen.queryByTestId("chat-composer")).toBeNull();
  };

  it("read-only at once; one more read brings the team's last words, then nothing asks", async () => {
    const { older } = await askingOlder();
    await act(async () => older.resolve(threadPage(CLOSED, [OLDER])));
    await isReadOnly(); // no time has passed: no poll yet
    expect(screen.getByText(OLDER.body)).toBeTruthy();
    expect(screen.getByText(HELLO.body)).toBeTruthy();
    expect(screen.queryByText(LAST.body)).toBeNull();
    expect(reads()).toHaveLength(2);

    api.read = () => Promise.resolve(threadPage(CLOSED, [LAST]));
    await nextPoll();
    expect(await screen.findByText(LAST.body)).toBeTruthy();
    expect(reads().at(-1)).toEqual({ after: `at-${HELLO.id}` });
    await nextPoll();
    await setAppState("background");
    await setAppState("active");
    await nextPoll();
    expect(reads()).toHaveLength(3);
    expect(screen.getByText(OLDER.body)).toBeTruthy();
    expect(said()).toEqual(["The team closed this conversation"]);
  });

  it("a read asked before the closing keeps its messages, and does not open it again", async () => {
    const { older, poll } = await askingOlder();
    await nextPoll();
    await act(async () => older.resolve(threadPage(CLOSED, [OLDER])));
    await isReadOnly();

    await act(async () => poll.resolve(threadPage(OPEN, [LAST])));
    expect(await screen.findByText(LAST.body)).toBeTruthy();
    await isReadOnly();

    // That read could not know what came last: one more is owed, and only one.
    const asked = reads().length;
    api.read = () => Promise.resolve(threadPage(CLOSED));
    await nextPoll();
    await nextPoll();
    expect(reads()).toHaveLength(asked + 1);
    expect(said()).toEqual(["The team closed this conversation"]);
  });

  it("closes it even when its messages have no place any more", async () => {
    // With no position to ask from, a poll reads the newest page; one that does not reach what is
    // held starts the thread over, and the older page asked before belongs to no thread.
    const { older, poll } = await askingOlder({ newest_cursor: null });
    await nextPoll();
    await act(async () => poll.resolve(threadPage(OPEN, [LAST], { next_cursor: "other" })));
    expect(await screen.findByText(LAST.body)).toBeTruthy();
    expect(screen.queryByText(HELLO.body)).toBeNull();

    await act(async () => older.resolve(threadPage(CLOSED, [OLDER])));
    await isReadOnly();
    expect(screen.queryByText(OLDER.body)).toBeNull();
  });

  it("an ended conversation's older pages wake no poll", async () => {
    api.read = (query) =>
      Promise.resolve(
        query?.cursor
          ? threadPage(CLOSED, [OLDER])
          : threadPage(CLOSED, [LAST, HELLO], { next_cursor: "older" }),
      );
    await open();
    await isReadOnly();
    await reachTop();
    expect(await screen.findByText(OLDER.body)).toBeTruthy();
    await nextPoll();
    await nextPoll();
    expect(reads()).toEqual([undefined, { cursor: "older" }]);
  });

  it("an older page that says open changes nothing: the newest read has that word", async () => {
    const { older } = await askingOlder();
    await act(async () =>
      older.resolve(threadPage({ ...OPEN, last_message_at: at(-DAY) }, [OLDER])),
    );
    expect(await screen.findByText(OLDER.body)).toBeTruthy();
    expect(client.getQueryData<SupportThread>(supportThreadQueryKey(ID, 1))?.chat).toEqual(OPEN);
  });

  it("a message not sent can no longer be tried again", async () => {
    await openThread([HELLO], { next_cursor: "older" });
    api.send = () => Promise.reject(new NetworkError(false));
    await send("Are you there?");
    await screen.findByText(NOT_SENT);
    api.read = () => Promise.resolve(threadPage(CLOSED, [OLDER]));
    await reachTop();
    await isReadOnly();

    expect(screen.getByTestId("chat-pending-status")).toHaveTextContent(/^Not sent$/);
    await act(async () => fireEvent.press(screen.getByLabelText("You, not sent: Are you there?")));
    expect(posts(MESSAGES)).toHaveLength(1);
  });
});

describe("closed, told by a page with more after it (#886 round 3)", () => {
  const FIRST = Array.from({ length: 20 }, (_, i) => supportMessage(105 + i));
  const LAST = supportMessage(101, { body: "All sorted. Closing this now." });
  const HELD = supportMessage(130, { body: "Hello, how can we help?" });
  const MORE = { more_after: true, newest_cursor: "next" };
  const thread = () => client.getQueryData<SupportThread>(supportThreadQueryKey(ID, 1));

  /** The next poll finds the conversation closed, twenty messages and one more page, not here yet. */
  async function closingPoll(first = threadPage(CLOSED, FIRST, MORE)) {
    const rest = deferred<ThreadAnswer>();
    api.read = (query) => (query?.after === "next" ? rest.promise : Promise.resolve(first));
    await nextPoll();
    expect(reads().at(-1)).toEqual({ after: "next" });
    return rest;
  }
  const isReadOnly = async () => {
    expect(await screen.findByTestId("support-chat-closed")).toBeTruthy();
    expect(screen.queryByTestId("chat-composer")).toBeNull();
    expect(screen.queryByRole("button", { name: /Not sent/ })).toBeNull();
  };
  /** The last page comes with a later poll: every message once, and nothing asks from then on. */
  async function catchesUp(extra: SupportMessage[] = []) {
    api.read = (query) =>
      Promise.resolve(
        query?.after === "next" ? threadPage(CLOSED, [LAST]) : threadPage(CLOSED, FIRST, MORE),
      );
    await nextPoll();
    expect(await screen.findByText(LAST.body)).toBeTruthy();
    expect(thread()?.messages.map(({ id }) => id)).toEqual(
      [...extra, LAST, ...FIRST, HELD].map(({ id }) => id),
    );
    const asked = reads().length;
    await nextPoll();
    await setAppState("background");
    await setAppState("active");
    await nextPoll();
    expect(reads()).toHaveLength(asked);
    await isReadOnly();
    expect(said().filter((words) => words === "The team closed this conversation")).toHaveLength(1);
  }

  it("read-only while the next page is on its way, which then brings the last words", async () => {
    await openThread([HELD]);
    const rest = await closingPoll();
    await isReadOnly();
    expect(screen.queryByText(LAST.body)).toBeNull();

    const asked = reads().length;
    await act(async () => rest.resolve(threadPage(CLOSED, [LAST])));
    expect(await screen.findByText(LAST.body)).toBeTruthy();
    expect(thread()?.messages.map(({ id }) => id)).toEqual([LAST, ...FIRST, HELD].map((m) => m.id));
    await nextPoll();
    expect(reads()).toHaveLength(asked);
    expect(said()).toEqual(["The team closed this conversation"]);
  });

  it.each([
    ["no connection", () => new NetworkError(false)],
    ["a server error (502)", () => new ApiError(502, "bad_gateway")],
    ["too many reads (429)", () => new ApiError(429, "rate_limited")],
  ])(
    "%s on the next page does not open it again; a later poll reads the rest",
    async (_, error) => {
      await openThread([HELD]);
      const rest = await closingPoll();
      await act(async () => rest.reject(error()));
      await waitFor(() =>
        expect(client.getQueryState(supportThreadQueryKey(ID, 1))?.status).toBe("error"),
      );
      await isReadOnly();
      expect(screen.getByText(HELD.body)).toBeTruthy();
      await catchesUp();
      expect(posts(MESSAGES)).toEqual([]);
    },
  );

  it("a conversation still waiting for the team shows it closed, not the wait", async () => {
    await openThread([HELD]);
    client.setQueryData<SupportThread>(
      supportThreadQueryKey(ID, 1),
      (held) => held && { ...held, chat: WAITING },
    );
    expect(await screen.findByTestId("support-chat-waiting")).toBeTruthy();
    await closingPoll();
    await isReadOnly();
    expect(screen.queryByTestId("support-chat-waiting")).toBeNull();
  });

  it("a press before the screen redraws sends nothing", async () => {
    await openThread([HELD]);
    await type("One more thing");
    const rest = deferred<ThreadAnswer>();
    const first = deferred<ThreadAnswer>();
    api.read = (query) => (query?.after === "next" ? rest.promise : first.promise);
    await nextPoll();
    await act(async () => {
      first.resolve(threadPage(CLOSED, FIRST, MORE));
      for (let turn = 0; turn < 50 && thread()?.chat.status !== "closed"; turn += 1)
        await Promise.resolve();
      expect(thread()?.chat.status).toBe("closed");
      fireEvent.press(screen.getByTestId("chat-send"));
    });
    await isReadOnly();
    expect(screen.getByLabelText("You, not sent: One more thing")).toBeTruthy();
    expect(posts(MESSAGES)).toEqual([]);
  });

  it("a retry waiting behind another is not sent once it is closed, and asks nothing", async () => {
    await openThread([HELD]);
    api.send = () => Promise.reject(new NetworkError(false));
    for (const text of ["First", "Second"]) {
      await send(text);
      await screen.findByRole("button", { name: new RegExp(`not sent: ${text}`) });
    }
    expect(posts(MESSAGES)).toHaveLength(2);
    const answer = deferred<SupportMessage>();
    api.send = () => answer.promise;
    for (const text of ["First", "Second"])
      await act(async () =>
        fireEvent.press(screen.getByRole("button", { name: new RegExp(`not sent: ${text}`) })),
      );
    expect(posts(MESSAGES)).toHaveLength(3);

    await closingPoll();
    await isReadOnly();
    const asked = reads().length;
    await act(async () => answer.reject(new ApiError(409, "support_chat_closed")));
    await screen.findByLabelText("You, not sent: Second");
    expect(posts(MESSAGES)).toHaveLength(3);
    expect(reads()).toHaveLength(asked); // the thread knows why: the read on its way is enough
    await isReadOnly();
  });

  it("a message that got through before the closing stays, and the rest is still read", async () => {
    await openThread([HELD]);
    const answer = deferred<SupportMessage>();
    api.send = () => answer.promise;
    await send("Thanks, that is all");
    await closingPoll();
    await isReadOnly();

    const stored = supportMessage(100, { sender: "me", body: "Thanks, that is all" });
    await act(async () => answer.resolve(stored));
    await waitFor(() => expect(thread()?.messages.map(({ id }) => id)).toContain(stored.id));
    await isReadOnly();
    await catchesUp([stored]);
    expect(posts(MESSAGES)).toHaveLength(1);
  });

  it("a page that says there is more without saying where is not the last one", async () => {
    await openThread([HELD]);
    api.read = () => Promise.resolve(threadPage(CLOSED, FIRST, { ...MORE, newest_cursor: null }));
    await nextPoll();
    await isReadOnly();
    expect(thread()?.ended).toBe(false);
    await catchesUp();
  });
});

describe("gone, loading and errors", () => {
  it("a 404: not available, a way to the conversations, and nothing asked again", async () => {
    api.read = () => Promise.reject(new ApiError(404, "not_found"));
    const result = await open();
    expect(await screen.findByTestId("support-chat-gone")).toBeTruthy();
    expect(screen.getByText("This conversation isn't available")).toBeTruthy();
    expect(screen.queryByTestId("chat-composer")).toBeNull();
    await nextPoll();
    expect(reads()).toHaveLength(1);

    await fireEvent.press(screen.getByTestId("support-chat-gone-action"));
    expect(await screen.findByText("conversations -")).toBeTruthy();
    expect(result.getPathname()).toBe(LIST);
  });

  it.each(["123", "7C000000-0000-4000-8000-000000000001", `${ID}0`])(
    "an id that is not one (%s): not available, and nothing asked",
    async (id) => {
      await open(`${LIST}/${id}`);
      expect(await screen.findByTestId("support-chat-gone")).toBeTruthy();
      await nextPoll();
      expect(apiGet).not.toHaveBeenCalled();
    },
  );

  it("placeholders while it loads, under the subject the list already knows", async () => {
    const first = deferred<ThreadAnswer>();
    api.read = () => first.promise;
    client.setQueryData(supportChatsQueryKey(1), {
      pages: [chatsPage([OPEN])],
      pageParams: [undefined],
    });
    await open();
    expect(screen.getByTestId("chat-loading")).toBeTruthy();
    expect(screen.getByTestId("support-chat-subject-title")).toHaveTextContent("Payout question");
    expect(screen.queryByTestId("chat-composer")).toBeNull();

    await act(async () => first.resolve(threadPage(OPEN, [HELLO])));
    expect(await screen.findByTestId("chat-list")).toBeTruthy();
    expect(screen.queryByTestId("chat-loading")).toBeNull();
  });

  it("no subject known yet: a placeholder on the bar too", async () => {
    const first = deferred<ThreadAnswer>();
    api.read = () => first.promise;
    await open();
    expect(screen.getByTestId("chat-peer-loading", HIDDEN)).toBeTruthy();
    expect(screen.queryByTestId("support-chat-subject-title")).toBeNull();
    await act(async () => first.resolve(threadPage(OPEN, [HELLO])));
    expect(await screen.findByTestId("support-chat-subject-title")).toBeTruthy();
  });

  it("no answer at all: says so, and Try again asks again", async () => {
    api.read = () => Promise.reject(new NetworkError(false));
    await open();
    expect(await screen.findByTestId("support-chat-error")).toBeTruthy();
    expect(screen.getByText("We couldn't load your messages")).toBeTruthy();

    api.read = () => Promise.resolve(threadPage(OPEN, [HELLO]));
    await fireEvent.press(screen.getByTestId("support-chat-error-action"));
    expect(await screen.findByTestId("chat-list")).toBeTruthy();
  });

  it("Back with nothing behind goes to the conversations", async () => {
    const result = await openThread();
    await fireEvent.press(screen.getByTestId("chat-back"));
    await waitFor(() => expect(result.getPathname()).toBe(LIST));
  });
});

describe("privacy and the contract", () => {
  it("every call is pinned to this session, and no cache key holds a subject or a message", async () => {
    await openThread([HELLO], { next_cursor: "older" });
    await act(async () => {
      (screen.getByTestId("chat-list").props.onEndReached as (info: object) => void)({});
    });
    await see(HELLO);
    await send("Private words");
    await waitFor(() => expect(said()).toEqual(["Message sent"]));

    const calls = [
      ...jest.mocked(apiGet).mock.calls.map(([, options]) => options),
      ...jest.mocked(apiPost).mock.calls.map(([, , options]) => options),
    ];
    expect(calls).toHaveLength(4);
    for (const options of calls)
      expect(options).toMatchObject({ auth: true, generation: 1, params: { chat_id: ID } });
    const keys = JSON.stringify(
      client
        .getQueryCache()
        .getAll()
        .map(({ queryKey }) => queryKey),
    );
    expect(keys).toContain(ID);
    expect(keys).not.toMatch(/Payout|Private|Hello/);
  });

  it("the list's pages are asked for the session that wanted them", async () => {
    const page = chatsPage([OPEN], "2");
    jest
      .mocked(apiGet)
      .mockImplementation((() => Promise.resolve(page)) as unknown as typeof apiGet);
    await client.infiniteQuery({ ...supportChatsQueryOptions(7), pages: 2 });
    expect(jest.mocked(apiGet).mock.calls).toMatchObject([
      ["/v1/support/chats", { auth: true, generation: 7, query: { cursor: undefined } }],
      ["/v1/support/chats", { auth: true, generation: 7, query: { cursor: "2" } }],
    ]);
  });

  it("a job with the same id keeps its own thread: neither chat reads or writes the other's", async () => {
    const job = {
      messages: [supportMessage(3, { body: "On my way to the job" })],
      olderCursor: null,
      newestCursor: "job",
      unreadCount: 1,
    };
    client.setQueryData(chatQueryKey(ID, 1), job);
    await open();
    expect(await screen.findByText(HELLO.body)).toBeTruthy();
    expect(screen.queryByText("On my way to the job")).toBeNull();
    // Its first read: nothing was held for this conversation.
    expect(reads()).toEqual([undefined]);

    await see(HELLO);
    await send("Private words");
    await waitFor(() => expect(said()).toEqual(["Message sent"]));
    expect(client.getQueryData(chatQueryKey(ID, 1))).toEqual(job);
  });

  it("nothing said in the conversation, sent or not, is written to the console", async () => {
    const written: string[] = [];
    const methods = ["log", "info", "debug", "warn", "error", "trace"] as const;
    const spies = methods.map((method) =>
      jest.spyOn(console, method).mockImplementation((...words: unknown[]) => {
        written.push(inspect(words, { depth: 8 }));
      }),
    );
    try {
      console.log("the spy hears this");
      const reply = supportMessage(6, { body: "Private reply" });
      await openThread([HELLO], { next_cursor: "older" });
      await reachTop();
      await see(HELLO);
      await send("Private words");
      await waitFor(() => expect(said()).toEqual(["Message sent"]));
      for (const failure of [
        new NetworkError(false),
        new ApiError(422, "message_too_long"),
        new ApiError(429, "rate_limited"),
        new ApiError(500, "server_error"),
        new ApiError(409, "support_chat_closed"),
      ]) {
        api.send = () => Promise.reject(failure);
        await send("Private words not sent");
        await act(async () => jest.advanceTimersByTime(400));
      }
      await type("Private draft");
      api.read = () => Promise.resolve(threadPage(CLOSED, [reply]));
      await nextPoll();
      expect(await screen.findByText(reply.body)).toBeTruthy();
    } finally {
      spies.forEach((spy) => spy.mockRestore());
    }
    expect(written[0]).toContain("the spy hears this");
    expect(written.join("\n")).not.toMatch(/Private|Hello|Payout/);
  });

  it("the composer's limit is this chat's own in the contract", () => {
    expect(MESSAGE_MAX_LENGTH).toBe(
      openapi.components.schemas.SupportChatMessageIn.properties.body.maxLength,
    );
  });
});

describe("the list behind it", () => {
  const listed = () =>
    client.getQueryData<{ pages: { items: SupportChat[]; unread_total: number }[] }>(
      supportChatsQueryKey(1),
    )?.pages[0];
  const hold = (items: SupportChat[], total: number, updatedAt: number) =>
    client.setQueryData(
      supportChatsQueryKey(1),
      { pages: [chatsPage(items, null, total)], pageParams: [undefined] },
      { updatedAt },
    );

  it("takes where the conversation stands and what was read in it", async () => {
    const other = chat(1, { unread_count: 1 });
    hold([OPEN, other], 3, NOW - 60_000);
    await openThread();
    await see(HELLO);
    await waitFor(() => expect(listed()?.items[0]?.unread_count).toBe(0));
    // Two read here; the other conversation's one is still unread.
    expect(listed()?.unread_total).toBe(1);
    expect(listed()?.items[1]).toEqual(other);

    api.read = () => Promise.resolve(threadPage({ ...CLOSED, unread_count: 0 }));
    await nextPoll();
    await waitFor(() => expect(listed()?.items[0]?.status).toBe("closed"));
    expect(listed()?.unread_total).toBe(1);
  });

  describe("answers that land late (#886 round 4)", () => {
    const other = chat(1, { unread_count: 4 });
    const LAST = supportMessage(1, { body: "All sorted. Closing this now." });
    const ONE_LEFT = { ...CLOSED, unread_count: 1 };
    const row = () => ({
      status: listed()?.items[0]?.status,
      unread: listed()?.items[0]?.unread_count,
      total: listed()?.unread_total,
    });
    const KEPT = { status: "closed", unread: 1, total: 5 };
    const tick = () => act(async () => jest.advanceTimersByTime(400));
    const listAnswers = (list: () => Promise<unknown>) => {
      const threadGet = jest.mocked(apiGet).getMockImplementation();
      jest
        .mocked(apiGet)
        .mockImplementation(((path: string, options: never) =>
          path === "/v1/support/chats"
            ? list()
            : threadGet?.(path as never, options)) as unknown as typeof apiGet);
    };
    const askHistory = async () => {
      const history = deferred<ThreadAnswer>();
      const next = api.read;
      api.read = (query) => (query?.cursor ? history.promise : next(query));
      await reachTop();
      return history;
    };

    it("the mark of an earlier message, after the closing: the last reply is still unread, and is marked once when it shows", async () => {
      hold([{ ...OPEN, unread_count: 1 }, other], 5, NOW - 60_000);
      await openThread([HELLO], { unread_count: 1 });
      const first = deferred<{ unread_count: number }>();
      api.mark = (upTo) =>
        upTo === HELLO.id ? first.promise : Promise.resolve({ unread_count: 0 });
      await see(HELLO);
      api.read = () => Promise.resolve(threadPage(ONE_LEFT, [LAST]));
      await nextPoll();
      await screen.findByText(LAST.body);

      // The API marked the first message before the team wrote the last one.
      await act(async () => first.resolve({ unread_count: 0 }));
      await tick();
      expect(row()).toEqual(KEPT);
      expect(posts(READ)).toEqual([{ up_to: HELLO.id }]);

      await see(LAST, HELLO);
      await tick();
      expect(posts(READ)).toEqual([{ up_to: HELLO.id }, { up_to: LAST.id }]);
      expect(row()).toEqual({ status: "closed", unread: 0, total: 4 });
    });

    it.each(["poll", "mark"])(
      "a %s from before the closing an older page told: the row keeps its unread reply",
      async (late) => {
        const unread = late === "mark" ? 1 : 0;
        hold([{ ...OPEN, unread_count: unread }, other], 4 + unread, NOW - 60_000);
        await openThread([HELLO], { unread_count: unread, next_cursor: "older" });
        const mark = deferred<{ unread_count: number }>();
        const poll = deferred<ThreadAnswer>();
        api.mark = () => mark.promise;
        api.read = () => poll.promise;
        if (late === "mark") await see(HELLO);
        else await nextPoll();
        const history = await askHistory();
        await act(async () => history.resolve(threadPage(ONE_LEFT, [supportMessage(50)])));
        await tick();
        expect(row()).toEqual(KEPT);

        await act(async () => {
          mark.resolve({ unread_count: 0 });
          poll.resolve(threadPage({ ...OPEN, unread_count: 0 }));
        });
        await tick();
        expect(row()).toEqual(KEPT);
      },
    );

    it("a poll asked before a mark but written after it: the reply it brings is unread", async () => {
      hold([{ ...OPEN, unread_count: 1 }, other], 5, NOW - 60_000);
      await openThread([HELLO], { unread_count: 1 });
      const poll = deferred<ThreadAnswer>();
      api.read = () => poll.promise;
      await nextPoll();
      await see(HELLO);
      await tick();
      expect(row()).toEqual({ status: "open", unread: 0, total: 4 });

      await act(async () => poll.resolve(threadPage({ ...OPEN, unread_count: 1 }, [LAST])));
      await tick();
      expect(row()).toEqual({ status: "open", unread: 1, total: 5 });
    });

    it.each(["its page", "another page"])(
      "the list asked before the thread learned it, the row on %s: the thread's word stays",
      async (where) => {
        const old = { ...OPEN, unread_count: 0 };
        hold([old, other], 4, NOW - 60_000);
        const list = deferred<ReturnType<typeof chatsPage>>();
        const threadGet = jest.mocked(apiGet).getMockImplementation();
        jest
          .mocked(apiGet)
          .mockImplementation(((path: string, options: never) =>
            path === "/v1/support/chats"
              ? list.promise
              : threadGet?.(path as never, options)) as unknown as typeof apiGet);
        await openThread([HELLO], { unread_count: 0 });
        await act(async () => {
          client.infiniteQuery({ ...supportChatsQueryOptions(1), pages: 1 }).catch(() => undefined);
        });
        api.read = () => Promise.resolve(threadPage(ONE_LEFT, [LAST]));
        await nextPoll();
        await tick();
        expect(row()).toEqual(KEPT);

        const items = where === "its page" ? [old, other] : [other];
        await act(async () => list.resolve(chatsPage(items, null, 4)));
        await tick();
        expect(listed()?.unread_total).toBe(5);
        if (where === "its page") expect(row()).toEqual(KEPT);
      },
    );

    it("the list asked after the thread learned it is the newer word, whatever the thread holds", async () => {
      hold([OPEN, other], 6, NOW - 60_000);
      await openThread();
      await see(HELLO);
      await tick();
      expect(row()).toEqual({ status: "open", unread: 0, total: 4 });

      listAnswers(() => Promise.resolve(chatsPage([{ ...OPEN, unread_count: 3 }, other])));
      await act(async () => {
        await client.infiniteQuery({ ...supportChatsQueryOptions(1), pages: 1 });
      });
      expect(row()).toEqual({ status: "open", unread: 3, total: 7 });
    });

    it("the closing told by an older page once the pro is back on the list: its row hears it", async () => {
      hold([{ ...OPEN, unread_count: 0 }, other], 4, NOW - 60_000);
      await openThread([HELLO], { unread_count: 0, next_cursor: "older" });
      const history = await askHistory();
      await act(async () => router.replace(LIST as Href));
      expect(screen.queryByTestId("support-chat-screen")).toBeNull();

      await act(async () => history.resolve(threadPage(ONE_LEFT, [supportMessage(50)])));
      await tick();
      expect(row()).toEqual(KEPT);
    });

    it("a mark confirmed once the pro is back on the list: its row hears it", async () => {
      hold([{ ...OPEN, unread_count: 1 }, other], 5, NOW - 60_000);
      await openThread([HELLO], { unread_count: 1 });
      const mark = deferred<{ unread_count: number }>();
      api.mark = () => mark.promise;
      await see(HELLO);
      await act(async () => router.replace(LIST as Href));
      await act(async () => mark.resolve({ unread_count: 0 }));
      await tick();
      expect(row()).toEqual({ status: "open", unread: 0, total: 4 });
    });

    it("the list's next page, asked before the thread learned it: the rows above keep it", async () => {
      const second = deferred<ReturnType<typeof chatsPage>>();
      listAnswers(() => second.promise);
      client.setQueryData(supportChatsQueryKey(1), {
        pages: [chatsPage([{ ...OPEN, unread_count: 0 }], "2", 4)],
        pageParams: [undefined],
      });
      await openThread([HELLO], { unread_count: 0 });
      const list = new InfiniteQueryObserver(client, supportChatsQueryOptions(1));
      await act(async () => {
        list.fetchNextPage().catch(() => undefined);
      });
      api.read = () => Promise.resolve(threadPage(ONE_LEFT, [LAST]));
      await nextPoll();
      await tick();
      expect(row()).toMatchObject({ status: "closed", unread: 1 });

      // It lands on the pages as they were when it was asked.
      await act(async () => second.resolve(chatsPage([other], null, 4)));
      await tick();
      expect(row()).toMatchObject({ status: "closed", unread: 1 });
      expect(unreadTotal(client.getQueryData(supportChatsQueryKey(1)))).toBe(5);
    });

    it("a thread of another session changes nothing in this one's list", async () => {
      const list = deferred<ReturnType<typeof chatsPage>>();
      jest.mocked(apiGet).mockImplementation((() => list.promise) as unknown as typeof apiGet);
      const read = client.infiniteQuery({ ...supportChatsQueryOptions(1), pages: 1 });
      client.setQueryData<SupportThread>(supportThreadQueryKey(ID, 2), {
        chat: CLOSED,
        messages: [],
        olderCursor: null,
        unreadCount: 9,
        ended: true,
        told: { page: 1e9, whole: true, asked: 1e9, landed: 1e9 },
      });
      list.resolve(chatsPage([OPEN, other]));
      expect((await read).pages).toMatchObject([chatsPage([OPEN, other])]);
    });

    it("the list says closed while the thread still says open: closed is for good", async () => {
      hold([OPEN, other], 6, NOW - 60_000);
      const list = deferred<ReturnType<typeof chatsPage>>();
      listAnswers(() => list.promise);
      await openThread();
      await act(async () => {
        client.infiniteQuery({ ...supportChatsQueryOptions(1), pages: 1 }).catch(() => undefined);
      });
      await see(HELLO);
      await tick();
      expect(row()).toEqual({ status: "open", unread: 0, total: 4 });

      await act(async () => list.resolve(chatsPage([ONE_LEFT, other])));
      await tick();
      expect(row()).toEqual(KEPT);
    });

    it.each(["lands", "fails on its second page"])(
      "the list says closed, and %s: the thread behind it closes at once, and still reads what is left",
      async (end) => {
        const second = deferred<ReturnType<typeof chatsPage>>();
        const page = (item: SupportChat, next: string | null, total: number) =>
          chatsPage([item], next, total);
        client.setQueryData(supportChatsQueryKey(1), {
          pages: [page({ ...OPEN, unread_count: 0 }, "2", 4), page(other, null, 4)],
          pageParams: [undefined, "2"],
        });
        await openThread([HELLO], { unread_count: 0 });
        const answers = [Promise.resolve(page(ONE_LEFT, "2", 5)), second.promise];
        listAnswers(() => answers.shift()!);
        api.read = () => new Promise(() => undefined);
        await act(async () => {
          client.infiniteQuery({ ...supportChatsQueryOptions(1), pages: 2 }).catch(() => undefined);
        });
        expect(await screen.findByText("The team closed this conversation")).toBeTruthy();
        expect(screen.queryByTestId("chat-input")).toBeNull();
        expect(row()).toMatchObject({ status: "closed", unread: 1 });

        await act(async () =>
          end === "lands"
            ? second.resolve(page(other, null, 5))
            : second.reject(new NetworkError(false)),
        );
        await tick();
        expect(row()).toMatchObject({ status: "closed", unread: 1 });
        expect(unreadTotal(client.getQueryData(supportChatsQueryKey(1)))).toBeGreaterThanOrEqual(5);

        api.read = () => Promise.resolve(threadPage(ONE_LEFT, [LAST]));
        await nextPoll();
        expect(await screen.findByText(LAST.body)).toBeTruthy();
      },
    );

    it("the list says closed while the thread's first read is on its way: it opens closed", async () => {
      hold([{ ...OPEN, unread_count: 0 }, other], 4, NOW - 60_000);
      const first = deferred<ThreadAnswer>();
      api.read = () => first.promise;
      await open();
      listAnswers(() => Promise.resolve(chatsPage([ONE_LEFT, other])));
      await act(async () => {
        await client.infiniteQuery({ ...supportChatsQueryOptions(1), pages: 1 });
      });
      // Written before the closing, landed after it.
      await act(async () => first.resolve(threadPage({ ...OPEN, unread_count: 0 }, [HELLO])));
      expect(await screen.findByText(HELLO.body)).toBeTruthy();
      expect(screen.getByText("The team closed this conversation")).toBeTruthy();
      expect(screen.queryByTestId("chat-input")).toBeNull();
      await tick();
      expect(row()).toEqual(KEPT);

      api.read = () => Promise.resolve(threadPage(ONE_LEFT, [LAST]));
      await nextPoll();
      expect(await screen.findByText(LAST.body)).toBeTruthy();
    });

    it("a list asked before the thread learned it never shows the old row, not even for a moment", async () => {
      hold([{ ...OPEN, unread_count: 0 }, other], 4, NOW - 60_000);
      await openThread([HELLO], { unread_count: 0 });
      const list = deferred<ReturnType<typeof chatsPage>>();
      listAnswers(() => list.promise);
      await act(async () => {
        client.infiniteQuery({ ...supportChatsQueryOptions(1), pages: 1 }).catch(() => undefined);
      });
      api.read = () => Promise.resolve(threadPage(ONE_LEFT, [LAST]));
      await nextPoll();
      await tick();
      const seen = [row()];
      const stop = client.getQueryCache().subscribe(() => void seen.push(row()));
      await act(async () =>
        list.resolve(chatsPage([{ ...OPEN, unread_count: 0 }, other], null, 4)),
      );
      await tick();
      stop();
      expect(seen.length).toBeGreaterThan(1);
      expect(seen).toEqual(seen.map(() => KEPT));
    });
  });

  /** Read a while ago; the list has heard since of 21 new messages. The thread asks for them. */
  async function openBehindTheList(status: SupportChat, rest: Promise<ThreadAnswer>) {
    const unread = { ...status, unread_count: 21 };
    client.setQueryData<SupportThread>(
      supportThreadQueryKey(ID, 1),
      {
        chat: OPEN,
        messages: [HELLO],
        olderCursor: null,
        unreadCount: 0,
        newestCursor: "held",
        ended: false,
        told: { page: 0, whole: true, asked: 0, landed: 0 },
      },
      { updatedAt: NOW - 60_000 },
    );
    hold([unread], 21, NOW - 30_000);
    const first = Array.from({ length: 20 }, (_, i) => supportMessage(105 + i));
    api.read = (query) =>
      query?.after === "next"
        ? rest
        : Promise.resolve(threadPage(unread, first, { more_after: true, newest_cursor: "next" }));
    await open();
    await screen.findByTestId("chat-list");
    await waitFor(() => expect(reads().at(-1)).toEqual({ after: "next" }));
  }

  it("a closing told before the last page keeps what is unread, even if that page fails", async () => {
    const rest = deferred<ThreadAnswer>();
    await openBehindTheList(CLOSED, rest.promise);
    expect(await screen.findByTestId("support-chat-closed")).toBeTruthy();
    expect(listed()?.items[0]).toMatchObject({ status: "closed", unread_count: 21 });
    expect(listed()?.unread_total).toBe(21);

    await act(async () => rest.reject(new NetworkError(false)));
    await waitFor(() =>
      expect(client.getQueryState(supportThreadQueryKey(ID, 1))?.status).toBe("error"),
    );
    expect(listed()?.items[0]?.unread_count).toBe(21);
    expect(listed()?.unread_total).toBe(21);
  });

  it("a page that says open writes nothing before the read ends", async () => {
    const rest = deferred<ThreadAnswer>();
    await openBehindTheList(OPEN, rest.promise);
    const state = client.getQueryState<SupportThread>(supportThreadQueryKey(ID, 1));
    expect(state?.dataUpdatedAt).toBe(NOW - 60_000);
    expect(state?.data).toMatchObject({ chat: OPEN, unreadCount: 0 });
    expect(listed()?.unread_total).toBe(21);

    await act(async () =>
      rest.resolve(threadPage({ ...OPEN, unread_count: 21 }, [supportMessage(101)])),
    );
    await waitFor(() =>
      expect(client.getQueryState(supportThreadQueryKey(ID, 1))?.dataUpdatedAt).toBeGreaterThan(
        NOW - 60_000,
      ),
    );
    expect(listed()?.unread_total).toBe(21);
  });

  it("a newer answer of the list's own stays", async () => {
    // Asked after everything the thread is about to learn.
    const newer = { ...chatsPage([{ ...OPEN, unread_count: 4 }]), asked: 1e9, landed: 1e9 };
    client.setQueryData(supportChatsQueryKey(1), { pages: [newer], pageParams: [undefined] });
    await openThread();
    await see(HELLO);
    await waitFor(() => expect(posts(READ)).toHaveLength(1));
    await nextPoll();
    expect(listed()?.items[0]?.unread_count).toBe(4);
    expect(listed()?.unread_total).toBe(4);
  });
});

describe("in Spanish", () => {
  it("every state reads in it", async () => {
    await act(async () => i18n.changeLanguage("es"));
    await openThread();
    expect(screen.getByTestId("chat-input").props.placeholder).toBe("Escribe a nuestro equipo");
    expect(screen.getByLabelText(/^El equipo, .+: Hello, how can we help\?$/)).toBeTruthy();
    api.read = () => Promise.resolve(threadPage(CLOSED));
    await nextPoll();
    expect(await screen.findByText("El equipo cerró esta conversación")).toBeTruthy();
    expect(screen.getByText("Iniciar una conversación nueva")).toBeTruthy();
  });
});
