import { InfiniteQueryObserver } from "@tanstack/react-query";

import { ApiError, apiGet, apiPost, NetworkError } from "@/api";
import { appendOlder } from "@/features/chat/thread";
import { changeThread } from "@/features/chat/threadApi";

import { deferred } from "../../../api/__tests__/helpers";
import {
  keepInList,
  supportChatsQueryKey,
  supportChatsQueryOptions,
  unreadTotal,
  type SupportChat,
} from "../api";
import {
  isThreadClosed,
  markSupportRead,
  readOlderSupport,
  sendSupportMessage,
  supportThreadQueryKey,
  supportThreadQueryOptions,
  type SupportMessage,
  type SupportThread,
} from "../thread";
import type { ListPage } from "../word";
import {
  chat,
  chatId,
  CHATS,
  chatsPage,
  newQueryClient,
  NOW,
  OPEN,
  supportMessage,
  threadPage,
} from "./helpers";

// The live chat's cache against a small server, with polls, history pages, read marks, sends and
// the list's pages in flight together: the server writes each answer at one moment and it lands at
// another, or never. The orders are random but fixed by their seed: `ORDERS=20000 FROM=5000` runs
// more of them. A failure prints its seed and every step. What the screens add is played by `app`:
// when they ask, and that they fold the threads into the list when either changes.

jest.mock("@/api", () => jest.requireActual("./helpers").apiMock());

const ORDERS = Number(process.env.ORDERS ?? 300);
const FROM = Number(process.env.FROM ?? 1);
const STEPS = 40;
const PAGE = 3;
const ID = chatId(0);
const MESSAGES = "/v1/support/chats/{chat_id}/messages";
const READ = "/v1/support/chats/{chat_id}/read";

type Asked = { query?: { cursor?: string; after?: string }; signal?: AbortSignal };
type Call = {
  name: string;
  write: () => unknown;
  written?: { answer: unknown };
  land: (answer: unknown) => void;
  fail: () => void;
};

/** The API's side: what is stored, and the calls that have not landed yet. */
function newServer(at: number) {
  const messages: SupportMessage[] = [];
  const calls: Call[] = [];
  const state = {
    closed: false,
    readTo: -1,
    /** What two more conversations have unread. */
    others: [4, 2],
    /** Whether the API counted a read that the phone cannot know of. */
    inexact: false,
    asks: 0,
    /** Of `others`, what a page of the list that landed has told. */
    told: 0,
  };
  const store = (sender: "team" | "me", body?: string) => {
    const n = messages.length;
    const created_at = new Date(NOW - 3_600_000 + n * 1000).toISOString();
    const stored = { ...supportMessage(n), sender, created_at, ...(body ? { body } : {}) };
    messages.push(stored);
    return stored;
  };
  const place = (id: string) => messages.findIndex((message) => message.id === id);
  const unread = () =>
    messages.filter(({ sender }, n) => n > state.readTo && sender === "team").length;
  const conversation = (): SupportChat => ({
    ...OPEN,
    status: state.closed ? "closed" : "open",
    unread_count: unread(),
  });
  const elsewhere = () => state.others.reduce((sum, count) => sum + count, 0);
  /** A conversation per page, this one on page `at`; the total is every conversation's. */
  const listPage = (cursor?: string) => {
    const rows = state.others.map((unread_count, n) => chat(n + 1, { unread_count }));
    rows.splice(at, 0, conversation());
    const n = Number(cursor ?? 0);
    const next = n + 1 < rows.length ? String(n + 1) : null;
    const others = elsewhere();
    // What the badge must not lose from the moment this page lands.
    const onLand = () => (state.told = Math.max(state.told, others));
    return Object.defineProperty(chatsPage([rows[n]!], next, unread() + others), "onLand", {
      value: onLand,
    });
  };
  const page = ({ cursor, after }: NonNullable<Asked["query"]> = {}) => {
    const start = after !== undefined ? Number(after) + 1 : undefined;
    const end = start !== undefined ? start + PAGE : Number(cursor ?? messages.length);
    const first = start ?? Math.max(0, end - PAGE);
    const items = messages.slice(first, end).reverse();
    return threadPage(conversation(), items, {
      next_cursor: start === undefined && first > 0 ? String(first) : null,
      newest_cursor: String(Math.min(end, messages.length) - 1),
      more_after: start !== undefined && end < messages.length,
    });
  };
  const ask = (name: string, write: () => unknown, signal?: AbortSignal) => {
    const answer = deferred<unknown>();
    const drop = () => void calls.splice(calls.indexOf(call), 1);
    const call: Call = {
      name: `${name}#${(state.asks += 1)}`,
      write,
      land: (value) => {
        drop();
        (value as { onLand?: () => void }).onLand?.();
        if (value instanceof ApiError) answer.reject(value);
        else answer.resolve(value);
      },
      fail: () => {
        drop();
        answer.reject(new NetworkError(false));
      },
    };
    calls.push(call);
    signal?.addEventListener("abort", () => calls.includes(call) && call.fail());
    return answer.promise;
  };
  const get = (path: string, { query, signal }: Asked) =>
    path === CHATS
      ? ask(query?.cursor ? "next page" : "list", () => listPage(query?.cursor), signal)
      : ask(query?.cursor ? "history" : "poll", () => page(query), signal);
  const post = (path: string, { body, up_to: upTo }: { body: string; up_to: string }) => {
    if (path !== READ) {
      const refused = () => new ApiError(409, "support_chat_closed");
      return ask("send", () => (state.closed ? refused() : store("me", body)));
    }
    return ask("mark", () => {
      state.readTo = Math.max(state.readTo, place(upTo));
      return { unread_count: unread() };
    });
  };
  return { messages, calls, state, store, place, unread, elsewhere, get, post };
}

/** A small seeded generator: the same seed gives the same order. */
function dice(seed: number) {
  let state = seed;
  const next = () => {
    state = (state + 0x6d2b79f5) | 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296;
  };
  return { below: (n: number) => Math.floor(next() * n), chance: (odds: number) => next() < odds };
}

/** Lets everything that landed reach the cache. */
const flush = () => new Promise<void>((resolve) => setImmediate(resolve));

/** The app: one phone, on the conversation or back on the list. */
function newApp(server: ReturnType<typeof newServer>) {
  const client = newQueryClient();
  const threadKey = supportThreadQueryKey(ID, 1);
  const thread = () => client.getQueryData<SupportThread>(threadKey);
  const list = () =>
    client.getQueryData<{ pages: ListPage[]; pageParams: unknown[] }>(supportChatsQueryKey(1));
  const row = () =>
    list()
      ?.pages.flatMap(({ items }) => items)
      .find(({ id }) => id === ID);
  const quiet = () => undefined;
  const observer = new InfiniteQueryObserver(client, {
    ...supportChatsQueryOptions(1),
    enabled: false,
  });
  const at = { screen: true, marked: -1 };
  let told: unknown;
  let pages: unknown;
  return {
    client,
    at,
    thread,
    list,
    row,
    poll: () => client.fetchQuery(supportThreadQueryOptions(client, ID, 1)).catch(quiet),
    refresh: () => client.infiniteQuery({ ...supportChatsQueryOptions(1), pages: 1 }).catch(quiet),
    nextPage: () => observer.fetchNextPage().catch(quiet),
    history: (cursor: string) =>
      readOlderSupport(client, ID, 1, cursor).then(
        (page) =>
          changeThread<SupportThread>(client, threadKey, 1, (held) =>
            held.olderCursor === cursor ? { ...held, ...appendOlder(held, page) } : undefined,
          ),
        quiet,
      ),
    send: () => sendSupportMessage(client, ID, "Hi", 1).catch(quiet),
    back: () => client.cancelQueries({ queryKey: threadKey }),
    /** The newest message on screen that is new is marked read, once (`useReadMarker`). */
    look: (up: number) => {
      const shown = thread()
        ?.messages.slice(up)
        .find(({ sender }) => sender === "team");
      const place = shown ? server.place(shown.id) : -1;
      if (!shown || place <= at.marked || !thread()?.unreadCount) return false;
      at.marked = place;
      markSupportRead(client, ID, shown.id, 1).catch(quiet);
      return true;
    },
    /** What the screens do once the thread or the list changed. */
    effects: () => {
      const changed = (at.screen && told !== thread()?.told) || pages !== list();
      told = thread()?.told;
      pages = list();
      if (changed) keepInList(client, 1);
    },
  };
}

type Play = {
  server: ReturnType<typeof newServer>;
  app: ReturnType<typeof newApp>;
  roll: ReturnType<typeof dice>;
  slow: string;
};

const EVENTS = {
  landed: 9,
  failed: 1,
  "team writes": 3,
  "team closes": 2,
  look: 5,
  poll: 6,
  history: 5,
  list: 2,
  "next page": 3,
  send: 1,
  "back or open": 1,
  "another conversation": 1,
  "read on another phone": 1,
};
const BAG = Object.entries(EVENTS).flatMap(([event, times]) => Array<string>(times).fill(event));
/** The answers that travel slowly in an order: the others overtake them. */
const SLOW = ["mark", "poll", "history", "list", "next page", "none"];

const written = (call: Call) => (call.written ??= { answer: call.write() }).answer;

/** One event; undefined when it cannot happen now. */
function step({ server, app, roll: { below, chance }, slow }: Play): string | undefined {
  const { calls, state } = server;
  const event = BAG[below(BAG.length)]!;
  const call = calls[below(Math.max(1, calls.length))];
  const onItsWay = (kind: string) => calls.some(({ name }) => name.startsWith(`${kind}#`));
  const held = app.thread();
  switch (event) {
    case "landed":
      if (!call || (call.name.startsWith(`${slow}#`) && chance(0.85))) return undefined;
      call.land(written(call));
      return `landed ${call.name}`;
    case "failed":
      if (!call) return undefined;
      if (chance(0.5)) written(call);
      if (call.name.startsWith("mark")) state.inexact = true;
      call.fail();
      return `failed ${call.name}${call.written ? " (written)" : ""}`;
    case "team writes": {
      if (state.closed) return undefined;
      const many = chance(0.2) ? PAGE + 2 : 1;
      for (let n = 0; n < many; n += 1) server.store("team");
      return `team writes ${many}`;
    }
    case "team closes":
      if (state.closed || chance(0.5)) return undefined;
      state.closed = true;
      return event;
    case "look":
      return app.at.screen && app.look(chance(0.7) ? 0 : below(3)) ? event : undefined;
    case "poll":
      if (!app.at.screen || onItsWay("poll") || held?.ended) return undefined;
      void app.poll();
      return event;
    case "history":
      if (!app.at.screen || onItsWay("history") || !held?.olderCursor) return undefined;
      void app.history(held.olderCursor);
      return event;
    case "list":
      if (onItsWay("list") || onItsWay("next page")) return undefined;
      void app.refresh();
      return event;
    case "next page":
      if (onItsWay("list") || onItsWay("next page") || !app.list()?.pages.at(-1)?.next_cursor)
        return undefined;
      void app.nextPage();
      return event;
    case "send":
      if (!app.at.screen || !held || onItsWay("send")) return undefined;
      void app.send();
      return isThreadClosed(app.client, ID, 1) ? "send refused" : event;
    case "back or open":
      app.at.screen = !app.at.screen;
      if (!app.at.screen) void app.back();
      return app.at.screen ? "open" : "back";
    case "another conversation":
      state.others[below(2)]! += 1;
      return event;
    default:
      if (chance(0.7)) return undefined;
      state.readTo = Math.max(state.readTo, below(server.messages.length));
      state.inexact = true;
      return event;
  }
}

const isClosed = (of?: SupportChat) => of?.status === "closed";
const sends = () => jest.mocked(apiPost).mock.calls.filter(([path]) => path === MESSAGES).length;

/** What must hold after every step, whatever is still on its way. */
function check({ server, app }: Play, before: { thread: boolean; row: boolean; sends: number }) {
  const held = app.thread();
  const row = app.row();
  const pages = app.list()?.pages ?? [];
  // Closed is for good, and nothing more is posted.
  if (before.thread) expect(isClosed(held?.chat)).toBe(true);
  if (before.thread) expect(sends()).toBe(before.sends);
  if (before.row && row) expect(row.status).toBe("closed");
  if (held && isClosed(row)) expect(isClosed(held.chat)).toBe(true);
  let least = 0;
  if (held) {
    const unseen = held.messages.filter(
      ({ id, sender }) => sender === "team" && server.place(id) > server.state.readTo,
    ).length;
    least = isClosed(held.chat) ? server.unread() : unseen;
    // A message on the phone that the API still counts unread is never counted read.
    expect(held.unreadCount).toBeGreaterThanOrEqual(unseen);
    if (row) expect(row.unread_count).toBeGreaterThanOrEqual(unseen);
    // Nor, once the closing is known, one that is not on the phone yet.
    if (isClosed(held.chat)) {
      expect(held.unreadCount).toBeGreaterThanOrEqual(server.unread());
      if (row) expect(row.status).toBe("closed");
      if (row) expect(row.unread_count).toBeGreaterThanOrEqual(server.unread());
    }
  }
  // Nor does the badge lose one: of the other conversations as last told, or of this one.
  if (pages.length === 0) return;
  expect(unreadTotal(app.list() as never)).toBeGreaterThanOrEqual(server.state.told + least);
}

/** One order from its seed: its steps, then everything lands and the phone catches up. */
async function play(seed: number) {
  const roll = dice(seed);
  const server = newServer(roll.below(3));
  const app = newApp(server);
  const order = { server, app, roll, slow: SLOW[roll.below(SLOW.length)]! };
  const steps: string[] = [];
  jest.mocked(apiPost).mockClear();
  jest.mocked(apiGet).mockImplementation(server.get as unknown as typeof apiGet);
  jest.mocked(apiPost).mockImplementation(server.post as unknown as typeof apiPost);
  const settle = async () => {
    await flush();
    app.effects();
  };
  const rest = async () => {
    for (let n = 0; n < 60 && (server.calls.length > 0 || !app.thread()?.ended); n += 1) {
      server.calls.slice().forEach((call) => call.land(written(call)));
      await settle();
      if (server.calls.length === 0 && !app.thread()?.ended) void app.poll();
    }
  };
  const first = 1 + roll.below(6);
  for (let n = 0; n < first; n += 1) server.store("team");
  try {
    void app.refresh();
    server.calls[0]?.land(written(server.calls[0]));
    await settle();
    for (let done = 0; done < STEPS;) {
      const before = {
        thread: isClosed(app.thread()?.chat),
        row: isClosed(app.row()),
        sends: sends(),
      };
      const event = step(order);
      if (event === undefined) continue;
      done += 1;
      steps.push(event);
      await settle();
      check(order, before);
      // The server writes most answers soon: it is the way back that takes long.
      for (const call of server.calls.filter((one) => !one.written && roll.chance(0.5))) {
        written(call);
        steps.push(`(written ${call.name})`);
      }
    }

    server.state.closed = true;
    app.at.screen = true;
    steps.push("rest");
    await rest();
    const ids = app.thread()?.messages.map(({ id }) => id) ?? [];
    expect(app.thread()?.ended).toBe(true);
    expect(ids).toEqual(
      server.messages
        .slice(-ids.length)
        .map(({ id }) => id)
        .reverse(),
    );
    // The count is the API's own. It may say more, never less, when a mark got no answer or
    // another phone read: this one cannot know.
    const exact = !server.state.inexact;
    if (exact) expect(app.thread()?.unreadCount).toBe(server.unread());
    expect(app.thread()?.unreadCount).toBeGreaterThanOrEqual(server.unread());
    // A list asked now says what the API has, whatever the thread holds.
    void app.refresh();
    await rest();
    expect(unreadTotal(app.list() as never)).toBe(server.unread() + server.elsewhere());
    if (app.row())
      expect(app.row()).toMatchObject({ status: "closed", unread_count: server.unread() });
  } catch (error) {
    throw new Error(`order ${seed}, slow ${order.slow}: ${steps.join(" | ")}\n${String(error)}`, {
      cause: error,
    });
  }
}

describe("the live chat's counts, whatever order the answers land in", () => {
  const TENTHS = Array.from({ length: 10 }, (_, n) => n);
  it.each(TENTHS)(
    "random orders, part %i",
    async (part) => {
      for (let seed = FROM + part; seed < FROM + ORDERS; seed += TENTHS.length) await play(seed);
    },
    60_000,
  );
});
