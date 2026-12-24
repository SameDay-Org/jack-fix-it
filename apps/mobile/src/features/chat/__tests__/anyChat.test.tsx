import i18n from "@/i18n";

import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react-native";
import type { ReactNode } from "react";

import { ApiError, apiGet, apiPost, isCurrentGeneration, NetworkError } from "@/api";

import { deferred } from "../../../api/__tests__/helpers";
import { freezeClock, newQueryClient, NOW } from "../../quotes/__tests__/helpers";
import {
  addSent,
  appendOlder,
  mergeAfter,
  mergeNewest,
  threadRows,
  type Pending,
  type Thread,
  type ThreadMessage,
  type ThreadPage,
} from "../thread";
import { keepSent, keepUnread, readThread, readUnlessGone, useOlderPages } from "../threadApi";
import { LIST_EDGE, ThreadList, useThreadScroll } from "../ThreadList";
import { useNewestVisible } from "../useNewestVisible";
import { useReadMarker } from "../useReadMarker";
import { useSendQueue, type SendQueueOptions } from "../useSendQueue";

// The chat's shared pieces with a chat that is not a job's (#741): its other side is "team", its
// messages carry no receipt, and its thread holds something of its own beside the messages.

jest.mock("@/api", () => ({
  ...jest.requireActual("../../../api/errors"),
  onSignOut: jest.fn(() => () => undefined),
  apiConfig: { timeoutMs: 15_000 },
  apiGet: jest.fn(),
  apiPost: jest.fn(),
  isCurrentGeneration: jest.fn(() => true),
  sessionGeneration: jest.fn(() => 1),
  useSessionGeneration: jest.fn(() => 1),
  useSession: jest.fn(() => ({ status: "signedIn", user: null })),
  setSessionUser: jest.fn(),
  logout: jest.fn(),
}));
jest.mock("expo-router", () => jest.requireActual("../../quotes/__tests__/helpers").routerMock);
// Reduce Motion on: nothing here waits for an animation.
jest.mock("react-native-reanimated", () => ({
  __esModule: true,
  ...jest.requireActual<typeof import("react-native-reanimated")>("react-native-reanimated"),
  useReducedMotion: jest.fn(() => true),
}));

type TeamMessage = { id: string; sender: "me" | "team"; body: string; created_at: string };
type TeamThread = Thread<TeamMessage> & { topic: string };

const HIDDEN = { includeHiddenElements: true };
const CHAT = "9b000000-0000-4000-8000-000000000741";
const keyOf = (chatId: string, generation: number) => ["team-chat", chatId, generation] as const;
const KEY = keyOf(CHAT, 1);

const message = (n: number, sender: TeamMessage["sender"] = "team"): TeamMessage => ({
  id: `d0000000-0000-4000-8000-00000000000${n}`,
  sender,
  body: `Message ${n}`,
  created_at: new Date(NOW + n * 60_000).toISOString(),
});
const page = (
  items: TeamMessage[],
  rest: Partial<ThreadPage<TeamMessage>> = {},
): ThreadPage<TeamMessage> => ({
  items,
  next_cursor: null,
  newest_cursor: null,
  more_after: false,
  unread_count: 0,
  ...rest,
});
const held = (messages: TeamMessage[], rest: Partial<TeamThread> = {}): TeamThread => ({
  messages,
  olderCursor: null,
  unreadCount: 0,
  topic: "Payouts",
  ...rest,
});
const ids = (thread: Thread<TeamMessage> | undefined) => thread?.messages.map(({ id }) => id);

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);
const cached = () => client.getQueryData<TeamThread>(KEY);

beforeEach(() => {
  freezeClock();
  client = newQueryClient();
  jest.mocked(apiGet).mockReset();
  jest.mocked(apiPost).mockReset();
  jest.mocked(isCurrentGeneration).mockReset().mockReturnValue(true);
});

afterEach(() => {
  // The job's endpoints are never asked for another chat.
  expect(apiGet).not.toHaveBeenCalled();
  expect(apiPost).not.toHaveBeenCalled();
  jest.useRealTimers();
});

describe("a thread of another chat's messages", () => {
  it("merges its pages with no receipts in them, and puts my side apart from the team's", () => {
    const first = mergeNewest(undefined, page([message(2), message(1)], { newest_cursor: "n2" }));
    const next = mergeAfter(first, page([message(3, "me")], { newest_cursor: "n3" }));

    expect(ids(next)).toStrictEqual([message(3).id, message(2).id, message(1).id]);
    expect(next.messages[0]).toStrictEqual(message(3, "me"));
    expect(next.newestCursor).toBe("n3");
    const sides = threadRows(next.messages, []).flatMap((row) =>
      row.kind === "message" ? [row.side] : [],
    );
    expect(sides).toStrictEqual(["mine", "theirs", "theirs"]);
  });

  it("keeps what else the thread holds when an older page or a sent message joins", () => {
    const thread = held([message(2)], { olderCursor: "o1", newestCursor: "n2", local: ["x"] });

    expect(appendOlder(thread, page([message(1)], { unread_count: 9 }))).toStrictEqual({
      ...thread,
      messages: [message(2), message(1)],
      olderCursor: null,
    });
    expect(addSent(thread, message(3, "me"))).toStrictEqual({
      ...thread,
      messages: [message(3, "me"), message(2)],
      local: ["x", message(3).id],
    });
  });
});

describe("readThread", () => {
  it("asks the newest page, then only what came after it, page by page", async () => {
    let thread: Thread<TeamMessage> | undefined;
    const ask = jest.fn<Promise<ThreadPage<TeamMessage>>, [query?: { after: string }]>();
    ask.mockResolvedValueOnce(page([message(1)], { newest_cursor: "n1" }));
    thread = await readThread(() => thread, ask);

    ask.mockResolvedValueOnce(page([message(2)], { newest_cursor: "n2", more_after: true }));
    ask.mockResolvedValueOnce(page([message(3)], { newest_cursor: "n3" }));
    thread = await readThread(() => thread, ask);

    expect(ask.mock.calls).toStrictEqual([[], [{ after: "n1" }], [{ after: "n2" }]]);
    expect(ids(thread)).toStrictEqual([message(3).id, message(2).id, message(1).id]);
  });
});

describe("useOlderPages", () => {
  it("asks the chat's own way, with its cursor, and keeps the rest of its thread", async () => {
    client.setQueryData(KEY, held([message(2)], { olderCursor: "o1", unreadCount: 4 }));
    const answer = deferred<ThreadPage<TeamMessage>>();
    const ask = jest.fn(() => answer.promise);
    const { result } = await renderHook(() => useOlderPages(CHAT, 1, keyOf, ask), { wrapper });
    await act(async () => void result.current.load());
    expect(ask.mock.calls).toStrictEqual([[CHAT, 1, "o1"]]);
    await waitFor(() => expect(result.current.state).toBe("loading"));

    await act(async () => answer.resolve(page([message(1)], { next_cursor: "o0" })));

    await waitFor(() => expect(result.current.state).toBe("idle"));
    expect(cached()).toStrictEqual(
      held([message(2), message(1)], { olderCursor: "o0", unreadCount: 4 }),
    );
  });
});

describe("keepSent and keepUnread", () => {
  it("change the messages and the count of the thread at the chat's key, and nothing else", async () => {
    client.setQueryData(KEY, held([message(1)], { unreadCount: 2 }));

    await keepSent(client, KEY, 1, message(2, "me"));
    keepUnread(client, KEY, 1, 0);

    expect(cached()).toStrictEqual(
      held([message(2, "me"), message(1)], { unreadCount: 0, local: [message(2).id] }),
    );
  });

  it("leave the thread alone for a session that is gone", async () => {
    const before = held([message(1)], { unreadCount: 2 });
    client.setQueryData(KEY, before);
    jest.mocked(isCurrentGeneration).mockReturnValue(false);

    await keepSent(client, KEY, 1, message(2, "me"));
    keepUnread(client, KEY, 1, 0);

    expect(cached()).toStrictEqual(before);
  });
});

describe("a chat that is gone (404), at the chat's key", () => {
  const before = held([message(1)], { olderCursor: "o1", unreadCount: 2 });
  const gone = new ApiError(404, "not_found");
  /** The thread was held, and its next read ended on `error`. */
  const lastReadFailed = async (error: unknown) => {
    client.setQueryData(KEY, before);
    await client
      .fetchQuery({ queryKey: KEY, queryFn: () => Promise.reject(error), retry: false })
      .catch(() => undefined);
  };
  const lateAnswers = async () => {
    const answer = deferred<ThreadPage<TeamMessage>>();
    const { result } = await renderHook(() => useOlderPages(CHAT, 1, keyOf, () => answer.promise), {
      wrapper,
    });
    await act(async () => void result.current.load());
    keepUnread(client, KEY, 1, 0);
    await keepSent(client, KEY, 1, message(2, "me"));
    await act(async () => answer.resolve(page([message(0)])));
  };

  it("takes no late answer: the thread and the 404 its read ended on stay", async () => {
    await lastReadFailed(gone);
    await lateAnswers();

    expect(client.getQueryState(KEY)).toMatchObject({ status: "error", error: gone });
    expect(cached()).toBe(before);
  });

  it("a read that fails for another reason ends on the 404 again; an answer is taken", async () => {
    const offline = new NetworkError(false);
    const fails = () => Promise.reject(offline);
    await lastReadFailed(gone);

    await expect(readUnlessGone(client, KEY, 1, fails)).rejects.toBe(gone);
    await expect(readUnlessGone(client, KEY, 1, () => Promise.resolve("back"))).resolves.toBe(
      "back",
    );
    // A session that is over has its own error to tell, and a chat that is not gone its own.
    jest.mocked(isCurrentGeneration).mockReturnValue(false);
    await expect(readUnlessGone(client, KEY, 1, fails)).rejects.toBe(offline);
    jest.mocked(isCurrentGeneration).mockReturnValue(true);
    await lastReadFailed(new ApiError(502, "bad_gateway"));
    await expect(readUnlessGone(client, KEY, 1, fails)).rejects.toBe(offline);
  });

  it("any other error is not the end: the answers still count", async () => {
    await lastReadFailed(new ApiError(502, "bad_gateway"));
    await lateAnswers();

    expect(ids(cached())).toStrictEqual([message(2).id, message(1).id, message(0).id]);
    expect(cached()?.unreadCount).toBe(0);
  });
});

describe("useSendQueue with another chat's send", () => {
  const refusal = new ApiError(409, "team_chat_closed", undefined);

  async function sendWith(options: Pick<SendQueueOptions, "deliver" | "isClosed">) {
    const listeners = { onClosed: jest.fn(), onDone: jest.fn() };
    const view = await renderHook(() => useSendQueue(CHAT, 1, { ...listeners, ...options }), {
      wrapper,
    });
    await act(async () => view.result.current.send("Hello team"));
    await waitFor(() => expect(listeners.onDone).toHaveBeenCalledTimes(1));
    return { ...listeners, result: view.result };
  }

  it("sends through it, for the chat and the session the message was typed in", async () => {
    const deliver = jest.fn().mockResolvedValue(message(1, "me"));
    const { onDone, result } = await sendWith({ deliver });

    expect(deliver.mock.calls).toStrictEqual([[client, CHAT, "Hello team", 1]]);
    expect(onDone).toHaveBeenCalledWith("sent");
    await waitFor(() => expect(result.current.pending).toStrictEqual([]));
  });

  it("tries a failed message once however many taps, and again once that try failed", async () => {
    const retried = deferred<TeamMessage>();
    const deliver = jest
      .fn<Promise<unknown>, unknown[]>()
      .mockRejectedValueOnce(new NetworkError(false))
      .mockReturnValueOnce(retried.promise)
      .mockResolvedValue(message(1, "me"));
    const { result, onDone } = await sendWith({ deliver });
    await waitFor(() => expect(result.current.pending[0]?.state).toBe("failed"));
    const [failed] = result.current.pending;

    const { retry } = result.current;
    await act(async () => {
      retry(failed!.localId);
      retry(failed!.localId);
    });
    await act(async () => retried.reject(new NetworkError(true)));
    await waitFor(() => expect(result.current.pending[0]?.state).toBe("failed"));
    expect(deliver).toHaveBeenCalledTimes(2);

    await act(async () => result.current.retry(failed!.localId));
    await waitFor(() => expect(result.current.pending).toStrictEqual([]));
    expect(deliver).toHaveBeenCalledTimes(3);
    expect(onDone.mock.calls).toStrictEqual([["failed"], ["failed"], ["sent"]]);
  });

  it("takes the refusal the chat calls closed as closed", async () => {
    const isClosed = jest.fn((error: ApiError) => error.code === "team_chat_closed");
    const { onClosed, onDone } = await sendWith({
      deliver: jest.fn().mockRejectedValue(refusal),
      isClosed,
    });

    expect(isClosed).toHaveBeenCalledWith(refusal);
    expect(onClosed).toHaveBeenCalledTimes(1);
    expect(onDone).toHaveBeenCalledWith("closed");
  });

  it("without a word for closed, only the job chat's own refusal closes it", async () => {
    const { onClosed, onDone } = await sendWith({ deliver: jest.fn().mockRejectedValue(refusal) });

    expect(onDone).toHaveBeenCalledWith("refused");
    expect(onClosed).not.toHaveBeenCalled();
  });
});

describe("useReadMarker with another chat's mark", () => {
  it("marks through it, and says the count it answers with", async () => {
    const mark = jest.fn().mockResolvedValue(0);
    const onUnread = jest.fn();
    const thread = held([message(2), message(1)], { unreadCount: 2 });
    await renderHook(() => useReadMarker(CHAT, 1, thread, message(2).id, onUnread, mark), {
      wrapper,
    });

    await waitFor(() => expect(onUnread).toHaveBeenCalledWith(0));
    expect(mark.mock.calls).toStrictEqual([[client, CHAT, message(2).id, 1]]);
  });
});

describe("ThreadList without receipts", () => {
  const SENDING: Pending = { localId: "1-1", body: "On its way", at: NOW, state: "sending" };

  type TeamListProps = { receipts?: boolean; messages?: ThreadMessage[] };
  function TeamList({ receipts, messages = [message(2, "me"), message(1)] }: TeamListProps) {
    const rows = threadRows(messages, [SENDING]);
    const { listRef, toNewest: _toNewest, ...scroll } = useThreadScroll();
    const visible = useNewestVisible(1, rows, LIST_EDGE);
    return (
      <ThreadList
        rows={rows}
        listRef={listRef}
        scroll={scroll}
        visible={visible}
        older={{ state: "idle", load: jest.fn() }}
        more={false}
        start="This is the start of your messages with the team."
        peerName="The team"
        now={NOW}
        closed={false}
        onRetry={jest.fn()}
        receipts={receipts}
      />
    );
  }
  const mine = () => screen.getByTestId(`chat-message-${message(2).id}`);

  it("draws and says no receipt on my stored message; one on its way keeps its clock", async () => {
    await render(<TeamList receipts={false} />);

    expect(within(mine()).queryByTestId("chat-receipt", HIDDEN)).toBeNull();
    expect(mine().props.accessibilityLabel).toMatch(/: Message 2$/);
    const sending = screen.getByTestId("chat-pending-1-1");
    expect(within(sending).getByTestId("chat-receipt-clock", HIDDEN)).toBeTruthy();
  });

  it("draws and says it when nothing turns it off", async () => {
    await render(<TeamList />);

    expect(within(mine()).getByTestId("chat-receipt", HIDDEN)).toBeTruthy();
    expect(mine().props.accessibilityLabel).toMatch(/: Message 2\. Sent$/);
  });

  // The note tells the writer their contact details were hidden: it has nothing to do with receipts.
  it.each([
    ["en", false, "We hid contact details. Keep the conversation in John Got It."],
    ["en", true, "We hid contact details. Keep the conversation in John Got It."],
    ["es", false, "Ocultamos datos de contacto. Mantén la conversación en John Got It."],
    ["es", true, "Ocultamos datos de contacto. Mantén la conversación en John Got It."],
  ])("my masked message says so, in %s, receipts %s", async (language, receipts, note) => {
    await i18n.changeLanguage(language);
    try {
      const masked = { ...message(2, "me"), redacted: true };
      await render(<TeamList receipts={receipts} messages={[masked, message(1)]} />);

      expect(within(mine()).getByTestId("chat-redacted-note")).toHaveTextContent(note);
      expect((mine().props.accessibilityLabel as string).endsWith(`. ${note}`)).toBe(true);
      expect(screen.getAllByTestId("chat-redacted-note")).toHaveLength(1);
      expect(within(mine()).queryAllByTestId("chat-receipt", HIDDEN)).toHaveLength(
        receipts ? 1 : 0,
      );
    } finally {
      await i18n.changeLanguage("en");
    }
  });

  it("names the other side as the chat does, and starts with the chat's own line", async () => {
    await render(<TeamList receipts={false} />);

    const theirs = screen.getByTestId(`chat-message-${message(1).id}`);
    expect(theirs.props.accessibilityLabel).toMatch(/^The team, .*: Message 1$/);
    expect(screen.getByText("This is the start of your messages with the team.")).toBeTruthy();
  });
});
