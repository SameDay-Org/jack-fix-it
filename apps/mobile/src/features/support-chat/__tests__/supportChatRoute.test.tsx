import "@/i18n";

import { router } from "expo-router";
import { act, fireEvent, renderRouter, screen, waitFor } from "expo-router/testing-library";
import { createElement } from "react";
import { Text } from "react-native";
import * as Reanimated from "react-native-reanimated";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { deferred, user } from "../../../api/__tests__/helpers";
import { ApiError, NetworkError } from "../../../api/errors";
import AppLayout, { unstable_settings as appSettings } from "../../../app/(app)/_layout";
import SupportLayout, {
  unstable_settings as supportSettings,
} from "../../../app/(app)/support/_layout";
import ChatRoute from "../../../app/(app)/support/chats/[id]";
import ChatsRoute from "../../../app/(app)/support/chats/index";
import { redirectSystemPath } from "../../../app/+native-intent";
import AuthLayout, { unstable_settings as authSettings } from "../../../app/(auth)/_layout";
import { METRICS, SIGNED_OUT, WithQuery } from "../../auth/__tests__/helpers";
import { SessionGate } from "../../auth/SessionGate";
import { receivePushTap } from "../../notifications/pushTaps";
import { TabsLayout } from "../../tabs/TabsLayout";
import { chat, chatId, chatsPage, OPEN, supportMessage, threadPage, WAITING } from "./helpers";

type MockSession = ReturnType<typeof import("@/api").useSession>;
const mockSession = { state: SIGNED_OUT as MockSession };

// The reads the screens and the push's check make, by path.
const mockApiGet = jest.fn<Promise<unknown>, [string, { params?: { chat_id?: string } }?]>();
const mockApiPost = jest.fn<Promise<unknown>, [string]>();

jest.mock("@/api", () => ({
  ...jest.requireActual<typeof import("../../../api/errors")>("../../../api/errors"),
  apiConfig: { timeoutMs: 15_000 },
  apiGet: (...args: [string]) => mockApiGet(...args),
  apiPost: (...args: [string]) => mockApiPost(...args),
  onSignOut: jest.fn(() => () => undefined),
  beforeSignOut: jest.fn(() => () => undefined),
  useSession: () => mockSession.state,
  sessionGeneration: () => 1,
  isCurrentGeneration: (generation: number) => generation === 1,
  useSessionGeneration: () => 1,
  logout: jest.fn(async () => undefined),
  restoreSession: jest.fn(async () => undefined),
}));
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

// The URLs the running app receives, as `expo-linking` hands them to Expo Router's subscription.
type UrlListener = (event: { url: string }) => void;
const urlListeners = new Set<UrlListener>();
Object.assign(jest.requireMock<object>("expo-linking"), {
  addEventListener: (_type: "url", listener: UrlListener) => {
    urlListeners.add(listener);
    return { remove: () => urlListeners.delete(listener) };
  },
});

const CHATS = "/v1/support/chats";
const MESSAGES = "/v1/support/chats/{chat_id}/messages";
const LIST = "/support/chats";
const CHAT = OPEN.id;
const OTHER = chatId(1);
const linkTo = (id: string) => `${LIST}/${id}`;

// The real gate, groups, pro guard, support stack and screens; only Home is a stub.
const routes = {
  _layout: () =>
    createElement(
      SafeAreaProvider,
      { initialMetrics: METRICS },
      createElement(WithQuery, null, createElement(SessionGate)),
    ),
  "+native-intent": { redirectSystemPath },
  "(auth)/_layout": { default: AuthLayout, unstable_settings: authSettings },
  "(auth)/welcome": () => <Text>welcome</Text>,
  "(app)/_layout": { default: AppLayout, unstable_settings: appSettings },
  "(app)/(tabs)/_layout": TabsLayout,
  "(app)/(tabs)/index": () => <Text>home</Text>,
  "(app)/support/_layout": { default: SupportLayout, unstable_settings: supportSettings },
  "(app)/support/chats/index": ChatsRoute,
  "(app)/support/chats/[id]": ChatRoute,
};

const PRO: MockSession = { ...SIGNED_OUT, status: "signedIn", user: { ...user, role: "pro" } };
const CUSTOMER: MockSession = { ...SIGNED_OUT, status: "signedIn", user };

/** Which conversations were asked for, in order. */
const threadsAsked = () =>
  mockApiGet.mock.calls.filter(([path]) => path === MESSAGES).map(([, o]) => o?.params?.chat_id);

const start = async (session: MockSession, initialUrl = "/") => {
  mockSession.state = session;
  const result = await renderRouter(routes, { initialUrl });
  return result;
};
const openUrl = (url: string) =>
  act(async () => urlListeners.forEach((listener) => listener({ url })));
const tapPush = (url: string) => act(async () => receivePushTap(url));
const back = () => act(async () => router.back());

let thread: (id: string | undefined) => Promise<unknown>;

beforeEach(() => {
  jest.spyOn(Reanimated, "useReducedMotion").mockReturnValue(true);
  thread = (id) =>
    Promise.resolve(
      id === CHAT
        ? threadPage(OPEN, [supportMessage(5, { body: "Hello from the team" })])
        : threadPage(chat(1), [supportMessage(6, { body: "An old answer" })]),
    );
  mockApiPost.mockReset();
  mockApiPost.mockResolvedValue({ unread_count: 0 });
  mockApiGet.mockReset();
  mockApiGet.mockImplementation((path, options) =>
    path === CHATS
      ? Promise.resolve(chatsPage([OPEN, chat(1)]))
      : path === MESSAGES
        ? thread(options?.params?.chat_id)
        : Promise.reject(new NetworkError(false)),
  );
});

describe("a link to a conversation", () => {
  it("on a cold start: the conversation, with the conversations under it", async () => {
    const result = await start(PRO, linkTo(CHAT));
    expect(await screen.findByText("Hello from the team")).toBeTruthy();
    expect(result.getPathname()).toBe(linkTo(CHAT));

    await back();
    expect(result.getPathname()).toBe(LIST);
    expect(await screen.findByTestId("support-chats-screen")).toBeTruthy();
  });

  it.each([`jackfixit://support/chats/${CHAT}`, linkTo(CHAT)])(
    "reaching the running app (%s): the conversation, then the conversations, then Home",
    async (url) => {
      const result = await start(PRO);
      expect(screen.getByText("home")).toBeTruthy();
      await openUrl(url);
      expect(await screen.findByText("Hello from the team")).toBeTruthy();
      expect(result.getPathname()).toBe(linkTo(CHAT));

      await back();
      expect(result.getPathname()).toBe(LIST);
      // Back on the list it opens nothing again: the link was used once.
      await act(async () => undefined);
      expect(result.getPathname()).toBe(LIST);
      expect(result.getSearchParams()).toEqual({});
      await back();
      expect(result.getPathname()).toBe("/");
    },
  );

  it("reaching the app with another conversation open: the one it names", async () => {
    const result = await start(PRO, linkTo(OTHER));
    expect(await screen.findByText("An old answer")).toBeTruthy();
    await openUrl(`jackfixit://support/chats/${CHAT}`);
    expect(await screen.findByText("Hello from the team")).toBeTruthy();
    expect(result.getPathname()).toBe(linkTo(CHAT));
  });

  it("a forged `chat` on the conversations opens nothing and is dropped", async () => {
    const result = await start(PRO);
    await openUrl("jackfixit://support/chats?chat=../../jobs");
    expect(await screen.findByTestId("support-chats-screen")).toBeTruthy();
    expect(result.getPathname()).toBe(LIST);
    expect(result.getSearchParams()).toEqual({});
    expect(threadsAsked()).toEqual([]);
  });

  it.each([
    ["a customer", CUSTOMER, "/"],
    ["signed out", SIGNED_OUT as MockSession, "/welcome"],
  ])("%s: no conversation, and nothing asked", async (_, session, path) => {
    const result = await start(session);
    await openUrl(`jackfixit://support/chats/${CHAT}`);
    await waitFor(() => expect(result.getPathname()).toBe(path));
    expect(screen.queryByTestId("support-chat-screen")).toBeNull();
    expect(screen.queryByTestId("support-chats-screen")).toBeNull();
    expect(mockApiGet.mock.calls.filter(([asked]) => asked.startsWith(CHATS))).toEqual([]);
  });
});

describe("a push of the team's message", () => {
  it("opens the conversation over the screen the pro was on", async () => {
    const result = await start(PRO);
    await tapPush(linkTo(CHAT));
    expect(await screen.findByText("Hello from the team")).toBeTruthy();
    expect(result.getPathname()).toBe(linkTo(CHAT));
    await back();
    expect(result.getPathname()).toBe("/");
  });

  it("with that conversation on screen: it stays, with what is new in it", async () => {
    const result = await start(PRO, linkTo(CHAT));
    await screen.findByText("Hello from the team");
    thread = () => Promise.resolve(threadPage(OPEN, [supportMessage(1, { body: "And one more" })]));
    await tapPush(linkTo(CHAT));
    expect(await screen.findByText("And one more")).toBeTruthy();
    expect(result.getPathname()).toBe(linkTo(CHAT));
    await back();
    expect(result.getPathname()).toBe(LIST);
  });

  it.each([403, 404])("refused (%i), another account's push: nothing opens", async (status) => {
    thread = () => Promise.reject(new ApiError(status, undefined));
    const result = await start(PRO);
    await tapPush(linkTo(CHAT));
    await waitFor(() => expect(threadsAsked()).toEqual([CHAT]));
    await act(async () => undefined);
    expect(result.getPathname()).toBe("/");
  });

  it("no answer: the conversation's screen opens and says so", async () => {
    thread = () => Promise.reject(new NetworkError(false));
    const result = await start(PRO);
    await tapPush(linkTo(CHAT));
    expect(await screen.findByTestId("support-chat-error")).toBeTruthy();
    expect(result.getPathname()).toBe(linkTo(CHAT));
  });

  it("a customer's phone: nothing opens and nothing is asked", async () => {
    const result = await start(CUSTOMER);
    await tapPush(linkTo(CHAT));
    expect(result.getPathname()).toBe("/");
    expect(threadsAsked()).toEqual([]);
  });
});

describe("Start (decided with #741): the conversation opens", () => {
  let listed = chatsPage([]);
  beforeEach(() => {
    listed = chatsPage([]);
    thread = () => Promise.resolve(threadPage(WAITING));
    const answer = mockApiGet.getMockImplementation();
    mockApiGet.mockImplementation((path, options) =>
      path === CHATS ? Promise.resolve(listed) : (answer?.(path, options) ?? Promise.reject()),
    );
  });
  const pressStart = async () => {
    await fireEvent.changeText(await screen.findByTestId("support-chat-subject"), "Payouts");
    await fireEvent.press(screen.getByTestId("support-chat-start-action"));
  };

  it("on its waiting screen, over the list: Back shows the list with it on top", async () => {
    const result = await start(PRO, LIST);
    mockApiPost.mockImplementation(async () => {
      listed = chatsPage([WAITING]);
      return WAITING;
    });
    await pressStart();
    expect(await screen.findByTestId("support-chat-waiting")).toBeTruthy();
    expect(result.getPathname()).toBe(linkTo(WAITING.id));

    await back();
    expect(result.getPathname()).toBe(LIST);
    expect(await screen.findByTestId(`support-chat-${WAITING.id}`)).toBeTruthy();
    expect(screen.queryByTestId("support-chat-start")).toBeNull();
  });

  it("not once the pro has left the list: they stay where they went", async () => {
    const result = await start(PRO);
    await act(async () => router.push(LIST));
    const answer = deferred<unknown>();
    mockApiPost.mockReturnValue(answer.promise);
    await pressStart();
    await back();
    expect(result.getPathname()).toBe("/");

    await act(async () => answer.resolve(WAITING));
    await act(async () => undefined);
    expect(result.getPathname()).toBe("/");
    expect(screen.queryByTestId("support-chat-screen")).toBeNull();
  });
});
