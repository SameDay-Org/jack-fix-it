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

import { HomeBoard } from "./board";
import type { HomeAnswer } from "./home";
import { answer, card, failed, item, minutesAgo, NOW } from "./home-test-helpers";
import { BLINK_MS } from "./live";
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
  const { updatedAt, receivedAt } = useShellSlots();
  return createElement("time", { "data-received": receivedAt }, updatedAt ?? "never");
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
        createElement(HomeBoard, {
          initial,
          words: boardWords(locale),
          locale,
          title: PLAIN,
          name: "Sam",
          homePath: "/admin",
          reading: { everyMs: EVERY, slowMs: SLOW, signInPath: "/admin/login" },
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
const text = () => host.textContent ?? "";
const cards = () =>
  [...host.querySelectorAll("[data-card]")].map((node) => node.getAttribute("data-card"));
const rows = (key: string) =>
  [...host.querySelectorAll(`[data-card="${key}"] li`)].map((row) => row.textContent);

beforeEach(async () => {
  vi.useFakeTimers();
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
    const before = host.innerHTML;

    await read(EVERY, () => new Response(null, { status: 502 }));
    expect(host.innerHTML).toBe(before);
    await read(SLOW, () => Response.json(answer([failed("pros_pending")])));
    expect(host.innerHTML).toBe(before);
    expect(text()).not.toContain("could not be read");
    expect(document.title).toBe(`(2) ${PLAIN}`);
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
    expect(rows("pros_pending")).toHaveLength(1);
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
