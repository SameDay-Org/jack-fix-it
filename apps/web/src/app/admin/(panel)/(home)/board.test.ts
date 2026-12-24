// @vitest-environment jsdom
import { act, type AnchorHTMLAttributes, createElement, Fragment } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const router = vi.hoisted(() => ({ refresh: vi.fn<() => void>() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("next/link", () => ({
  default: (props: AnchorHTMLAttributes<HTMLAnchorElement>) => createElement("a", props),
}));

import { useShellSlots } from "@/components/panel/shell-slots";

import { LiveNavBadge } from "../nav-counts";
import { HomeBoard } from "./board";
import type { HomeAnswer } from "./home";
import { answer, card, failed, item, minutesAgo, NOW } from "./home-test-helpers";
import { AGE_TICK_MS, BLINK_MS, ROW_LEAVE_MS, ROW_NEW_MS } from "./live";
import { boardWords } from "./messages";

const EVERY = 10_000;
const SLOW = 60_000;
const PLAIN = "John Got It Operations";
const fetchMock = vi.fn<typeof fetch>();
let next: (() => Response)[] = [];
let root: Root;
let host: HTMLDivElement;

/** Each test's boards have times of their own (a millisecond apart): the reader remembers arrivals. */
let test = 0;
/** When a board says it was read: `later` seconds after the test's own start. */
const readAt = (later: number) => new Date(NOW.getTime() + test + later * 1000).toISOString();

/** The top bar's side of `PanelUpdated`: when the board says it was read, and when it arrived. */
function Updated() {
  const { updatedAt, receivedAt, live } = useShellSlots();
  return createElement(
    "time",
    { "data-received": receivedAt, "data-live": live },
    updatedAt ?? "never",
  );
}

/** The sidebar's side of `PanelCounts`: each section's badge, as the layout places them. */
const SECTIONS = ["home", "queue", "followups", "pros", "support", "disputes", "kpis"] as const;
function Sidebar() {
  return createElement(
    "nav",
    null,
    ...SECTIONS.map((section) =>
      createElement(
        "span",
        { key: section, "data-section": section },
        createElement(LiveNavBadge, { section, locale: "en" }),
      ),
    ),
  );
}

/** The board at a version, read `later` s on: the pros waiting (by first name), the new requests (by city). */
function board(version: string, pros: string[], requests: string[] = [], later = 0): HomeAnswer {
  return {
    ...answer(
      [
        card("requests_waiting", {
          target_seconds: 900,
          items: requests.map((id) => item(id, { label: { city: id } })),
        }),
        card("pros_pending", {
          items: pros.map((id) => item(id, { label: { first_name: id } })),
        }),
      ],
      { claimed_open: pros.length },
    ),
    version,
    generated_at: readAt(later),
  };
}

const open = (initial: HomeAnswer | null, locale: "en" | "es" = "en") =>
  act(async () =>
    root.render(
      createElement(
        Fragment,
        null,
        createElement(Updated),
        createElement(Sidebar),
        createElement(HomeBoard, {
          initial,
          words: boardWords(locale),
          locale,
          title: PLAIN,
          name: "Sam",
          homePath: "/admin",
          reading: {
            everyMs: EVERY,
            slowMs: SLOW,
            signInPath: "/admin/login",
            changePath: "/admin/change-password",
            busyPath: "/admin/session/busy",
          },
        }),
      ),
    ),
  );
/** The time to the next read, and its answer taken in. */
const read = (ms: number, response: () => Response) => {
  next.push(response);
  return act(() => vi.advanceTimersByTimeAsync(ms));
};
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const visibility = (state: "visible" | "hidden") =>
  act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: state });
    document.dispatchEvent(new Event("visibilitychange"));
  });
const text = () => host.lastElementChild?.textContent ?? "";
/** What the top bar is told about the board's reads: "live", "reconnecting", or nothing. */
const sign = () => host.querySelector("time")?.getAttribute("data-live") ?? null;
/** The board as drawn, whatever its ages say by now. */
const drawn = () => (host.lastElementChild?.innerHTML ?? "").replace(/\d+ min/g, "N min");
/** What a screen reader was last told. */
const announced = () => host.querySelector('p[role="status"]')?.textContent;
const cards = () =>
  [...host.querySelectorAll("[data-card]")].map((node) => node.getAttribute("data-card"));
/** The sidebar's badges: each section that has one, with its figure and its sentence. */
const badges = () =>
  Object.fromEntries(
    [...host.querySelectorAll("nav [data-section]")]
      .filter((slot) => slot.querySelector("[data-count]"))
      .map((slot) => [
        slot.getAttribute("data-section"),
        `${slot.querySelector("[data-count]")?.getAttribute("data-count")}: ${slot.querySelector(".sr-only")?.textContent}`,
      ]),
  );
const rows = (key: string) =>
  [...host.querySelectorAll(`[data-card="${key}"] li`)].map((row) => row.textContent);

beforeEach(async () => {
  // A clock of the tests' own: the greeting follows the reader's hour, and a run that crosses
  // noon or midnight would see it change under a board that did not.
  vi.useFakeTimers({ now: NOW });
  test += 1;
  next = [];
  fetchMock.mockImplementation(async () => {
    const response = next.shift();
    if (!response) throw new Error("a read the test did not expect");
    return response();
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("matchMedia", () => ({ matches: false }));
  document.title = PLAIN;
  await visibility("visible");
  host = document.createElement("div");
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  vi.unstubAllGlobals();
  fetchMock.mockReset();
  vi.useRealTimers();
});

describe("the open home board (#778)", () => {
  it("draws the board the page read, then each board a read brings, without the page", async () => {
    await open(board("v1", ["Ana"]));
    expect(rows("pros_pending")).toHaveLength(1);
    expect(text()).toContain("1 thing needs you.");
    expect(document.title).toBe(`(1) ${PLAIN}`);
    expect(host.querySelector("time")?.textContent).toBe(readAt(0));

    await read(EVERY, () => Response.json(board("v2", ["Ana", "Luis"], ["Doral"], 10)));
    expect(rows("pros_pending")).toHaveLength(2);
    expect(rows("pros_pending").join(" ")).toContain("Luis");
    expect(rows("requests_waiting").join(" ")).toContain("Request in Doral");
    expect(text()).toContain("3 things need you.");
    expect(document.title).toBe(`(3) ${PLAIN}`);
    expect(host.querySelector("time")?.textContent).toBe(readAt(10));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(router.refresh).not.toHaveBeenCalled();
  });

  it("a read that fails leaves the last board as it is: no error state, the same rows and count", async () => {
    await open(board("v1", ["Ana", "Luis"]));
    const before = drawn();
    expect(sign()).toBe("live");

    await read(EVERY, () => new Response(null, { status: 502 }));
    expect(drawn()).toBe(before);
    expect(sign()).toBe("reconnecting");
    await read(SLOW, () => Response.json(answer([failed("pros_pending")])));
    expect(drawn()).toBe(before);
    expect(sign()).toBe("reconnecting");
    expect(text()).not.toContain("could not be read");
    expect(document.title).toBe(`(2) ${PLAIN}`);

    // The first read that succeeds: live again, with what it brought.
    await read(SLOW, () => Response.json(board("v2", ["Ana", "Luis"], [], 130)));
    expect(sign()).toBe("live");
  });

  it("says nothing about its reads while there is no board: the error state does", async () => {
    await open(null);
    expect(sign()).toBeNull();
    await read(SLOW, () => Response.json(board("v1", ["Ana"])));
    expect(sign()).toBe("live");
  });

  it("goes on counting the ages between two reads, and a row turns urgent when its time comes", async () => {
    const waiting: HomeAnswer = {
      ...answer([
        card("requests_waiting", {
          target_seconds: 900,
          items: [
            item("r1", {
              label: { city: "Hollywood" },
              badge: "new",
              created_at: new Date(Date.parse(readAt(0)) - 14.5 * 60_000).toISOString(),
            }),
          ],
        }),
      ]),
      generated_at: readAt(0),
    };
    await open(waiting);
    expect(rows("requests_waiting")).toEqual(["Request in Hollywood14 min agoNew"]);

    // The reads fail: the board stays, and its own clock goes on in steps of 30 s.
    await read(EVERY, () => new Response(null, { status: 502 }));
    await advance(AGE_TICK_MS - EVERY - 1);
    expect(rows("requests_waiting")).toEqual(["Request in Hollywood14 min agoNew"]);
    await advance(1);
    expect(rows("requests_waiting")).toEqual(["Request in Hollywood15 min agoNew"]);
    await advance(AGE_TICK_MS - 1);
    expect(rows("requests_waiting")).toEqual(["Request in Hollywood15 min agoNew"]);
    await advance(1);
    expect(rows("requests_waiting")).toEqual(["Request in Hollywood15 min agoUrgent"]);
    expect(text()).toContain("Waiting longest: 15 min");
    expect(fetchMock).toHaveBeenCalledTimes(1); // the clock asked for nothing
  });

  it("counts a board's ages from that board: a new read starts from its own clock again", async () => {
    const at = (later: number): HomeAnswer => ({
      ...answer([
        card("pros_pending", {
          items: [
            item("Ana", {
              label: { first_name: "Ana" },
              created_at: new Date(Date.parse(readAt(0)) - 4.75 * 60_000).toISOString(),
            }),
          ],
        }),
      ]),
      version: `v${later}`,
      generated_at: readAt(later),
    });
    await open(at(0));
    expect(rows("pros_pending")).toEqual(["Ana4 min ago"]);
    await read(EVERY, () => new Response(null, { status: 502 }));
    await advance(AGE_TICK_MS - EVERY);
    expect(rows("pros_pending")).toEqual(["Ana5 min ago"]);
    // A read 40 s after the first says 5 min by its own clock; the 30 s counted here are not added.
    await read(SLOW - AGE_TICK_MS + EVERY, () => Response.json(at(40)));
    expect(rows("pros_pending")).toEqual(["Ana5 min ago"]);
    // And that board's ages go on from there, in their turn: a step each 30 s it is on screen.
    await read(EVERY, () => new Response(null, { status: 502 }));
    await advance(2 * AGE_TICK_MS - EVERY - 1);
    expect(rows("pros_pending")).toEqual(["Ana5 min ago"]);
    await advance(1);
    expect(rows("pros_pending")).toEqual(["Ana6 min ago"]);
  });

  it("counts its steps from when the board was drawn, not from the clock's half minutes: an age never runs ahead of the time", async () => {
    vi.setSystemTime(new Date("2026-12-21T15:00:25Z")); // 5 s before a half minute
    const aged = (later: number): HomeAnswer => ({
      ...answer([
        card("pros_pending", {
          items: [
            item("Ana", {
              label: { first_name: "Ana" },
              created_at: new Date(Date.parse(readAt(0)) - 280_000).toISOString(),
            }),
          ],
        }),
      ]),
      version: `v${later}`,
      generated_at: readAt(later),
    });
    await open(aged(0));
    expect(rows("pros_pending")).toEqual(["Ana4 min ago"]);
    // Past the half minute, 10 s after the draw: 4 min 50 s, whatever draws the board again.
    await read(EVERY, () => new Response(null, { status: 502 }));
    expect(sign()).toBe("reconnecting");
    expect(rows("pros_pending")).toEqual(["Ana4 min ago"]);
    await advance(AGE_TICK_MS - EVERY - 1);
    expect(rows("pros_pending")).toEqual(["Ana4 min ago"]);
    await advance(1);
    expect(rows("pros_pending")).toEqual(["Ana5 min ago"]); // 5 min 10 s
    // The next board says 5 min 20 s by its own clock: never back to 4.
    await read(SLOW - AGE_TICK_MS + EVERY, () => Response.json(aged(40)));
    expect(rows("pros_pending")).toEqual(["Ana5 min ago"]);
  });

  it("a row a read brings arrives marked new, and one that left closes in its place, then goes", async () => {
    await open(board("v1", ["Ana", "Luis"]));
    await read(EVERY, () => Response.json(board("v2", ["Eva", "Luis"], [], 10)));
    const list = () => [...host.querySelectorAll('[data-card="pros_pending"] li')];
    expect(rows("pros_pending")).toEqual(["Ana5 min ago", "Eva5 min ago", "Luis5 min ago"]);
    expect(list().map((row) => row.hasAttribute("data-new"))).toEqual([false, true, false]);
    expect(list().map((row) => row.hasAttribute("inert"))).toEqual([true, false, false]);
    expect(list()[0]?.hasAttribute("data-leaving")).toBe(true);

    await advance(ROW_LEAVE_MS);
    expect(rows("pros_pending")).toEqual(["Eva5 min ago", "Luis5 min ago"]);
    await advance(ROW_NEW_MS);
    expect(host.querySelectorAll("[data-new]")).toHaveLength(0);
  });

  it("gives the sidebar its badges while it is open: Home's total and each section's own count", async () => {
    await open(board("v1", ["Ana", "Luis"], ["Doral"]));
    expect(badges()).toEqual({
      home: "3: 3 things need you",
      queue: "1: 1 request waiting",
      pros: "2: 2 pros waiting",
    });

    // A read brings other counts: the badges follow, with no read of their own.
    await read(EVERY, () => Response.json(board("v2", ["Ana"], [], 10)));
    expect(badges()).toEqual({ home: "1: 1 thing needs you", pros: "1: 1 pro waiting" });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // A read that fails leaves the last board, and so its badges.
    await read(EVERY, () => new Response(null, { status: 502 }));
    expect(badges()).toEqual({ home: "1: 1 thing needs you", pros: "1: 1 pro waiting" });
  });

  it("words the badges in the reader's language", async () => {
    const tickets = card("support_open", { items: [item("t1"), item("t2")] });
    const dispute = card("disputes_open", { items: [item("d1")] });
    await open(answer([tickets, dispute]), "es");
    expect(badges()).toEqual({
      home: "3: 3 cosas te necesitan",
      support: "2: 2 tickets abiertos",
      disputes: "1: 1 disputa abierta",
    });
  });

  it("gives the sidebar no badge when nothing waits or no board could be read, and takes them back when it leaves", async () => {
    await open(null);
    expect(badges()).toEqual({});
    await act(async () => root.render(createElement(Sidebar)));
    await open(answer([card("support_open"), card("pros_pending")]));
    expect(badges()).toEqual({});

    await open(board("v1", ["Ana"]));
    expect(badges()).toEqual({ home: "1: 1 thing needs you", pros: "1: 1 pro waiting" });
    // The reader goes to another page: the sidebar stays, the board does not.
    await act(async () => root.render(createElement(Sidebar)));
    expect(badges()).toEqual({});
  });

  it("draws no row for a card that counts nothing, whatever rows it still carries", async () => {
    const counted = card("requests_waiting", { items: [item("r1")] });
    const stale = card("support_open", { count: 0, items: [item("t1")] });
    await open(answer([counted, stale]));

    expect(rows("requests_waiting")).toHaveLength(1);
    expect(rows("support_open")).toEqual([]);
    expect(text()).toContain("No ticket is open.");
  });

  it("the first row of an empty card arrives marked new, and the last one to leave closes", async () => {
    await open(board("v1", [], ["Hollywood"]));
    expect(rows("pros_pending")).toEqual([]);
    await read(EVERY, () => Response.json(board("v2", ["Ana"], ["Hollywood"], 10)));
    expect(host.querySelector('[data-card="pros_pending"] li')?.hasAttribute("data-new")).toBe(
      true,
    );

    await read(EVERY, () => Response.json(board("v3", [], ["Hollywood"], 20)));
    expect(host.querySelector('[data-card="pros_pending"] li')?.hasAttribute("inert")).toBe(true);
    expect(text()).toContain("No pro is waiting for review.");
    await advance(ROW_LEAVE_MS);
    expect(rows("pros_pending")).toEqual([]);
    expect(host.querySelector('[data-card="pros_pending"] ul')).toBeNull();
  });

  it("under Reduce Motion a read's rows are simply there: no mark, no row kept", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("reduce") }));
    await open(board("v1", ["Ana", "Luis"]));
    await read(EVERY, () => Response.json(board("v2", ["Eva", "Luis"], [], 10)));
    expect(rows("pros_pending")).toEqual(["Eva5 min ago", "Luis5 min ago"]);
    expect(host.querySelectorAll("[data-new], [data-leaving], [inert]")).toHaveLength(0);
  });

  /** The tickets (eight, the oldest further down than the one row shown) and one pro waiting. */
  const buried = (oldestMs: number): HomeAnswer => ({
    ...answer([
      card("pros_pending", {
        target_seconds: 172_800,
        items: [item("Ana", { label: { first_name: "Ana" } })],
      }),
      card("support_open", {
        count: 8,
        target_seconds: 86_400,
        oldest_at: new Date(Date.parse(readAt(0)) - oldestMs).toISOString(),
        items: [item("t1", { badge: "new", label: { topic: "app_problem" } })],
      }),
    ]),
    generated_at: readAt(0),
  });
  const headLine = (key: string) =>
    host.querySelector(`[data-card="${key}"] > div > p:last-of-type`);

  it("says in a card's head when its oldest row is past the target, though none of its rows is", async () => {
    await open(buried(86_400_000 - 45_000)); // 45 s short of its day
    expect(cards()).toEqual(["pros_pending", "support_open"]);
    expect(headLine("support_open")?.textContent).toBe("Waiting longest: 23 h");
    expect(headLine("support_open")?.className).toBe("text-xs text-panel-muted");
    expect(headLine("support_open")?.querySelector("svg")).toBeNull();

    // Its time comes while the board is open: the card goes first, and its head says why.
    await read(EVERY, () => new Response(null, { status: 502 }));
    await advance(2 * AGE_TICK_MS - EVERY);
    expect(cards()).toEqual(["support_open", "pros_pending"]);
    expect(rows("support_open")).toEqual(["App problem6 min agoNew"]);
    expect(headLine("support_open")?.textContent).toBe("Waiting longest: 1 day · Overdue");
    expect(headLine("support_open")?.className).toContain("text-panel-ink");
    expect(headLine("support_open")?.querySelector("svg")?.getAttribute("aria-hidden")).toBe(
      "true",
    );
    // A card within its target keeps its quiet line.
    expect(headLine("pros_pending")?.textContent).toBe("Waiting longest: 6 min");
    expect(headLine("pros_pending")?.querySelector("svg")).toBeNull();
  });

  it("says it in Spanish too, and never on a card with nothing waiting", async () => {
    const board = buried(2 * 86_400_000);
    const empty = card("requests_waiting", { target_seconds: 900 });
    await open({ ...board, cards: [...board.cards, empty] }, "es");
    expect(headLine("support_open")?.textContent).toBe("Espera más larga: 2 días · Fuera de plazo");
    expect(headLine("requests_waiting")?.querySelector("svg")).toBeNull();
    expect(headLine("requests_waiting")?.textContent).not.toContain("Fuera de plazo");
  });

  it("tells a screen reader what waits when it changes, not when the board opens", async () => {
    await open(board("v1", ["Ana", "Luis"]));
    expect(host.querySelectorAll('p[role="status"]')).toHaveLength(1);
    expect(announced()).toBe("");
    // The same count again is not said.
    await read(EVERY, () => Response.json(board("v2", ["Ana", "Eva"], [], 10)));
    expect(announced()).toBe("");
    await read(EVERY, () => Response.json(board("v3", ["Ana", "Eva", "Luis"], [], 20)));
    await advance(0);
    expect(announced()).toBe("3 things need you.");
  });

  it("with no board yet: the error state and its way back, then the board by itself", async () => {
    await open(null);
    expect(text()).toContain("The board could not be read. It tries again by itself.");
    expect(host.querySelector("a")?.getAttribute("href")).toBe("/admin");
    expect(cards()).toEqual([]);
    expect(host.querySelector("time")?.textContent).toBe("never");
    expect(document.title).toBe(PLAIN);

    await read(SLOW, () => Response.json(board("v1", ["Ana"])));
    expect(text()).not.toContain("could not be read");
    expect(cards()).toEqual(["requests_waiting", "pros_pending"]);
    expect(document.title).toBe(`(1) ${PLAIN}`);
  });

  it('"Try again" reads the page again: the board the page brings takes the error state\'s place', async () => {
    await open(null);
    expect(text()).toContain("The board could not be read.");
    await open(board("v1", ["Ana", "Luis"], [], 5));
    expect(text()).not.toContain("could not be read");
    expect(rows("pros_pending")).toHaveLength(2);
    expect(document.title).toBe(`(2) ${PLAIN}`);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("brought back by the browser's Back: the top bar counts from when that board first arrived", async () => {
    const first = board("v1", ["Ana"]);
    const arrival = Date.now();
    const received = () => Number(host.querySelector("time")?.getAttribute("data-received"));
    await open(first);
    expect(received()).toBe(arrival);
    await act(async () => root.unmount());
    await advance(2 * 3_600_000);

    root = createRoot(host);
    next.push(() => new Response(null, { status: 502 }));
    await open(first);
    await advance(0);
    expect(fetchMock).toHaveBeenCalledTimes(1); // read again at once, and that read failed
    // Its ages count the time away too: Ana had waited 5 minutes when the board was read.
    expect(rows("pros_pending")).toEqual(["Ana2 h ago"]);
    expect(received()).toBe(arrival); // two hours ago, not now

    await read(SLOW, () => Response.json(board("v2", ["Ana", "Luis"], [], 7300)));
    expect(received()).toBe(arrival + 2 * 3_600_000 + SLOW);
  });

  it("moves a card that turns urgent in a later read to the front", async () => {
    await open(board("v1", ["Ana"], ["Doral"]));
    expect(cards()).toEqual(["requests_waiting", "pros_pending"]);

    const late = board("v2", ["Ana"], ["Doral"], 10);
    late.cards[1] = card("pros_pending", {
      target_seconds: 60,
      oldest_at: minutesAgo(30),
      items: [item("Ana", { created_at: minutesAgo(30), badge: "urgent" })],
    });
    await read(EVERY, () => Response.json(late));
    expect(cards()).toEqual(["pros_pending", "requests_waiting"]);
  });

  it("in a hidden tab: a read 60 s on brings the new count to the title, which blinks once", async () => {
    await open(board("v1", ["Ana"]));
    await visibility("hidden");
    await read(SLOW - 1, () => Response.json(board("v2", ["Ana", "Luis"], [], 60)));
    expect(fetchMock).not.toHaveBeenCalled();
    await advance(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(document.title).toBe(PLAIN); // off for the blink
    await advance(BLINK_MS);
    expect(document.title).toBe(`(2) ${PLAIN}`);

    // The same version again: the count stays, and nothing blinks.
    await read(SLOW, () => Response.json(board("v2", ["Ana", "Luis"], [], 120)));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(document.title).toBe(`(2) ${PLAIN}`);
  });

  it("speaks the reader's language in the browser too, plurals included", async () => {
    await open(board("v1", ["Ana"]), "es");
    await read(EVERY, () => Response.json(board("v2", ["Ana", "Luis"], [], 10)));
    expect(text()).toContain("2 cosas te necesitan.");
    expect(text()).toContain("profesionales en espera");
  });

  it("writes what a read brings as text, never as markup (Vault N3)", async () => {
    await open(board("v1", ["Ana"]));
    await read(EVERY, () =>
      Response.json(board("v2", ['<img src=x onerror="x()">'], ["<b>Doral</b>"])),
    );
    expect(host.querySelector("img, b")).toBeNull();
    expect(text()).toContain('<img src=x onerror="x()">');
    expect(text()).toContain("Request in <b>Doral</b>");
  });
});
