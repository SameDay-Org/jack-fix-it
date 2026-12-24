import "@/i18n";

import { notifyManager, type QueryClient } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import { router } from "expo-router";
import { AppState, type AppStateStatus } from "react-native";

import { apiGet, NetworkError, useSession } from "@/api";

import { deferred } from "../../../api/__tests__/helpers";
import { supportChatsQueryKey, type SupportChatPage } from "../api";
import { LiveChatRow } from "../LiveChatRow";
import {
  chat,
  chatCursors,
  chatsPage,
  navigation,
  newQueryClient,
  OPEN,
  renderWithQuery,
  routeChats,
  signedIn,
  type Answers,
} from "./helpers";

jest.mock("@/api", () => jest.requireActual("./helpers").apiMock());
jest.mock("expo-router", () => jest.requireActual("./helpers").routerMock);

const mockApiGet = jest.mocked(apiGet);
const rowLabel = () => screen.getByTestId("account-live-chat").props.accessibilityLabel as string;

let answers: Answers;

/** Tells the AppState listeners still subscribed that the app moved to `state`. */
function appMoves(state: AppStateStatus): void {
  const { calls, results } = jest.mocked(AppState.addEventListener).mock;
  calls.forEach(([type, listener], index) => {
    const subscription = results[index]?.value as { remove: jest.Mock } | undefined;
    if (type !== "change" || subscription?.remove.mock.calls.length) return;
    (listener as (next: AppStateStatus) => void)(state);
  });
}

/** Waits until the list's read has ended with `status` and the row has been told of it. */
async function readEnds(client: QueryClient, status: "success" | "error"): Promise<void> {
  await waitFor(() =>
    expect(client.getQueryState(supportChatsQueryKey(1))).toMatchObject({
      status,
      fetchStatus: "idle",
    }),
  );
  // React Query tells its screens through one queue: what is queued now runs after the row's news.
  await act(() => new Promise<void>((told) => notifyManager.schedule(told)));
}

beforeEach(() => {
  navigation.reset();
  answers = new Map([[undefined, chatsPage([chat(1)])]]);
  jest.mocked(useSession).mockReturnValue(signedIn({ role: "pro" }));
  mockApiGet.mockReset();
  routeChats(mockApiGet, answers);
  jest.mocked(router.push).mockClear();
});

describe("LiveChatRow", () => {
  it("opens the conversations", async () => {
    await renderWithQuery(<LiveChatRow />);
    await fireEvent.press(screen.getByTestId("account-live-chat"));
    expect(router.push).toHaveBeenCalledWith("/support/chats");
  });

  it.each([
    [1, "Live chat, 1 unread message"],
    [12, "Live chat, 12 unread messages"],
  ])("says the %i unread of every conversation, the API's total", async (total, label) => {
    // The total counts conversations on later pages too: it is not the sum of this page's rows.
    answers.set(undefined, chatsPage([{ ...OPEN, unread_count: 1 }], "c1", total));
    await renderWithQuery(<LiveChatRow />);

    expect(await screen.findByLabelText(label)).toBeTruthy();
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined]);
  });

  it("with more pages loaded, the count is the newest answer's: the last page's", async () => {
    // The team wrote after the first page was read; the pro then scrolled to the second.
    answers.set(undefined, chatsPage([chat(1)], "c1", 1));
    answers.set("c1", chatsPage([chat(2)], null, 4));
    const client = newQueryClient();
    client.setQueryData(supportChatsQueryKey(1), {
      pages: [chatsPage([chat(1)], "c1", 1), chatsPage([chat(2)], null, 4)],
      pageParams: [undefined, "c1"],
    });
    await renderWithQuery(<LiveChatRow />, client);

    expect(await screen.findByLabelText("Live chat, 4 unread messages")).toBeTruthy();
  });

  it("says nothing under its name with nothing unread, while it loads, or when the read failed", async () => {
    const first = deferred<SupportChatPage>();
    mockApiGet.mockImplementation((() => first.promise) as unknown as typeof apiGet);
    const client = newQueryClient();
    const view = await renderWithQuery(<LiveChatRow />, client);
    expect(rowLabel()).toBe("Live chat");

    await act(async () => first.resolve(chatsPage([chat(1)])));
    await readEnds(client, "success");
    expect(rowLabel()).toBe("Live chat");
    await view.unmount();

    answers.set(undefined, new NetworkError(false, new Error("down")));
    routeChats(mockApiGet, answers);
    const offline = newQueryClient();
    await renderWithQuery(<LiveChatRow />, offline);
    await readEnds(offline, "error");
    expect(rowLabel()).toBe("Live chat");
    // Still the way in: the screen it opens says what went wrong.
    await fireEvent.press(screen.getByTestId("account-live-chat"));
    expect(router.push).toHaveBeenCalledWith("/support/chats");
  });

  it("back on the tab, it reads the first page again and alone, however deep the list went", async () => {
    const client = newQueryClient();
    answers.set(undefined, chatsPage([chat(1)], "c1", 0));
    answers.set("c1", chatsPage([chat(2)], null, 0));
    // The conversations screen loaded two pages before the pro came back.
    client.setQueryData(supportChatsQueryKey(1), {
      pages: [chatsPage([chat(1)], "c1", 0), chatsPage([chat(2)], null, 0)],
      pageParams: [undefined, "c1"],
    });
    await renderWithQuery(<LiveChatRow />, client);
    // Both pages are read anew as the row first shows: the list is still two pages deep.
    await waitFor(() => expect(chatCursors(mockApiGet)).toStrictEqual([undefined, "c1"]));
    await readEnds(client, "success");
    mockApiGet.mockClear();

    // The team answered while the pro was elsewhere.
    answers.set(undefined, chatsPage([{ ...OPEN, unread_count: 3 }, chat(1)], "c1"));
    await act(async () => navigation.setFocused(false));
    await act(async () => navigation.setFocused(true));

    expect(await screen.findByLabelText("Live chat, 3 unread messages")).toBeTruthy();
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined]);
  });

  it("back in the app, it reads again too", async () => {
    await renderWithQuery(<LiveChatRow />);
    await act(async () => undefined);
    mockApiGet.mockClear();

    answers.set(undefined, chatsPage([{ ...OPEN, unread_count: 1 }]));
    await act(async () => appMoves("active"));

    expect(await screen.findByLabelText("Live chat, 1 unread message")).toBeTruthy();
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined]);
  });

  it.each([
    [
      "the tab",
      async () => {
        await act(async () => navigation.setFocused(false));
        await act(async () => navigation.setFocused(true));
      },
    ],
    ["the app", () => act(async () => appMoves("active"))],
  ])(
    "back in %s with no connection, it keeps the last count and fails quietly",
    async (_, back) => {
      answers.set(undefined, chatsPage([{ ...OPEN, unread_count: 2 }]));
      const client = newQueryClient();
      await renderWithQuery(<LiveChatRow />, client);
      expect(await screen.findByLabelText("Live chat, 2 unread messages")).toBeTruthy();
      mockApiGet.mockClear();

      // A rejection nobody handles fails the test: Jest reports it as the test's own error.
      answers.set(undefined, new NetworkError(false, new Error("down")));
      await back();
      await readEnds(client, "error");
      expect(chatCursors(mockApiGet)).toStrictEqual([undefined]);
      expect(rowLabel()).toBe("Live chat, 2 unread messages");

      // The connection is back: so is the count, the next time.
      answers.set(undefined, chatsPage([{ ...OPEN, unread_count: 5 }]));
      await back();
      expect(await screen.findByLabelText("Live chat, 5 unread messages")).toBeTruthy();
    },
  );
});
