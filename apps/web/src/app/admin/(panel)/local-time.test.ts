// @vitest-environment jsdom
// @vitest-environment-options { "url": "https://panel.test/admin/queue" }
import { act, createElement } from "react";
import { hydrateRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";

import { element } from "@/lib/test-helpers";

import { LocalTime, ReaderZone } from "./local-time";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const MIAMI = "America/New_York";
const AUCKLAND = "Pacific/Auckland";

let container: HTMLDivElement;
let root: Root | null;
/** Each cookie as it is written, with its flags. */
let cookie: MockInstance<(value: string) => void>;

const time = (locale = "en") => createElement(LocalTime, { iso: "2026-11-07T14:30:00Z", locale });
const page = (zone: string, locale?: string) => element(ReaderZone, { zone }, time(locale));

/** The browser's own zone: Node reads TZ again each time that it is set. */
const browserIn = (zone: string) => vi.stubEnv("TZ", zone);

/** A page that the server wrote for `zone`, taken over by the browser; what the browser changed in it. */
async function takenOver(zone: string, server = (html: string) => html): Promise<MutationRecord[]> {
  container.innerHTML = server(renderToString(page(zone)));
  const changes: MutationRecord[] = [];
  const seen = new MutationObserver((records) => void changes.push(...records));
  seen.observe(container, { characterData: true, childList: true, subtree: true });
  await act(async () => {
    root = hydrateRoot(container, page(zone));
  });
  changes.push(...seen.takeRecords());
  seen.disconnect();
  return changes;
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.append(container);
  root = null;
  cookie = vi.spyOn(document, "cookie", "set");
});

afterEach(async () => {
  await act(async () => root?.unmount());
  container.remove();
  vi.restoreAllMocks();
  document.cookie = "jfi_zone=; Path=/admin; Max-Age=0";
  vi.unstubAllEnvs();
});

describe("a time, as the server writes it", () => {
  it.each([
    [MIAMI, "en", "Nov 7, 2026, 9:30 AM EST"],
    [MIAMI, "es", "7 nov 2026, 9:30 GMT-5"],
    ["Europe/London", "en", "Nov 7, 2026, 2:30 PM GMT"],
    [AUCKLAND, "en", "Nov 8, 2026, 3:30 AM GMT+13"],
  ])("is in the reader's zone: %s, %s", (zone, locale, text) => {
    // Whatever the server's own zone is.
    browserIn("Asia/Tokyo");
    container.innerHTML = renderToString(page(zone, locale));
    expect(container.textContent).toBe(text);
  });

  it("is in UTC where nothing says the reader's zone", () => {
    browserIn("Asia/Tokyo");
    container.innerHTML = renderToString(time());
    expect(container.textContent).toBe("Nov 7, 2026, 2:30 PM UTC");
  });
});

describe("a time, as the browser takes over", () => {
  it("is not touched when the server knew the reader's zone: no row can move (#931)", async () => {
    browserIn(MIAMI);
    const complaints = vi.spyOn(console, "error");
    expect(await takenOver(MIAMI)).toEqual([]);
    expect(container.textContent).toBe("Nov 7, 2026, 9:30 AM EST");
    expect(complaints).not.toHaveBeenCalled();
  });

  it.each([
    ["does not know it yet", "UTC"],
    ["knows the one that the reader left", MIAMI],
  ])("becomes the reader's own when the server %s", async (_what, zone) => {
    browserIn(AUCKLAND);
    expect(await takenOver(zone)).not.toEqual([]);
    expect(container.textContent).toBe("Nov 8, 2026, 3:30 AM GMT+13");
  });

  it.each([
    ["an hour", "8:30 AM CST"],
    ["half an hour", "9:00 AM EST"],
  ])(
    "is the browser's own where the server's rules for the zone are off by %s",
    async (_what, old) => {
      browserIn(MIAMI);
      const complaints = vi.spyOn(console, "error");
      await takenOver(MIAMI, (html) => html.replace("9:30 AM EST", old));
      expect(container.textContent).toBe("Nov 7, 2026, 9:30 AM EST");
      expect(complaints).not.toHaveBeenCalled();
    },
  );

  it("stays as the server spelled it where that is all that differs: no row can move", async () => {
    browserIn(MIAMI);
    const complaints = vi.spyOn(console, "error");
    const changes = await takenOver(MIAMI, (html) => html.replace(" AM EST", "\u202fAM GMT-5"));
    expect(changes).toEqual([]);
    expect(container.textContent).toBe("Nov 7, 2026, 9:30\u202fAM GMT-5");
    expect(complaints).not.toHaveBeenCalled();
  });
});

describe("the zone that the browser leaves for the server", () => {
  const FLAGS = "Path=/admin; Max-Age=31536000; SameSite=Lax; Secure";

  it("is written on each load, so a reader who moves is known by the next page", async () => {
    browserIn(MIAMI);
    await takenOver("UTC");
    expect(cookie.mock.lastCall).toEqual([`jfi_zone=America/New_York; ${FLAGS}`]);
    expect(document.cookie).toBe("jfi_zone=America/New_York");

    await act(async () => root?.unmount());
    browserIn(AUCKLAND);
    await takenOver(MIAMI);
    expect(cookie.mock.lastCall).toEqual([`jfi_zone=Pacific/Auckland; ${FLAGS}`]);
    expect(document.cookie).toBe("jfi_zone=Pacific/Auckland");
  });

  it("is UTC when the browser has no name for it", async () => {
    browserIn(MIAMI);
    vi.spyOn(Intl.DateTimeFormat.prototype, "resolvedOptions").mockReturnValue({
      timeZone: undefined,
    } as unknown as Intl.ResolvedDateTimeFormatOptions);
    await takenOver(MIAMI);
    expect(cookie.mock.calls).toEqual([[`jfi_zone=UTC; ${FLAGS}`]]);
  });
});
