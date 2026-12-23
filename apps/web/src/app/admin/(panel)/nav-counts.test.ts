// @vitest-environment jsdom
import { act, createElement, Fragment, Profiler } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import type { SectionId } from "./nav";
import { LiveNavBadge, type NavCounts, PanelCounts } from "./nav-counts";

const SECTIONS: readonly SectionId[] = ["home", "queue", "followups", "pros", "support", "kpis"];
let root: Root;
let host: HTMLDivElement;

/** The sidebar's side (a badge per section) and, when a page gives counts, the page's side. */
const draw = (counts: NavCounts | null) =>
  act(async () =>
    root.render(
      createElement(
        Fragment,
        null,
        ...SECTIONS.map((section) =>
          createElement(
            "p",
            { key: section, "data-section": section },
            createElement(LiveNavBadge, { section, locale: "en" }),
          ),
        ),
        counts ? createElement(PanelCounts, { counts }) : null,
      ),
    ),
  );
const slot = (section: SectionId) => host.querySelector(`[data-section="${section}"]`);
const figure = (section: SectionId) =>
  slot(section)?.querySelector("[data-count]")?.getAttribute("data-count") ?? null;
const said = (section: SectionId) => slot(section)?.querySelector(".sr-only")?.textContent ?? null;

beforeEach(() => {
  vi.stubGlobal("matchMedia", () => ({ matches: false }));
  host = document.createElement("div");
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  vi.unstubAllGlobals();
});

describe("the sidebar's badges from the open page (#778)", () => {
  it("show nothing while no page gives a count, and nothing on the server", async () => {
    await draw(null);
    expect(host.querySelector("[data-count]")).toBeNull();
    expect(host.textContent).toBe("");
    expect(
      renderToStaticMarkup(createElement(LiveNavBadge, { section: "home", locale: "en" })),
    ).toBe("");
  });

  it("show each section's figure and its sentence, and nothing for a section given none", async () => {
    await draw({
      home: { count: 7, label: "7 things need you" },
      queue: { count: 3, label: "3 requests waiting" },
      support: { count: 1, label: "1 ticket open" },
    });

    expect([figure("home"), said("home")]).toEqual(["7", "7 things need you"]);
    expect([figure("queue"), said("queue")]).toEqual(["3", "3 requests waiting"]);
    expect([figure("support"), said("support")]).toEqual(["1", "1 ticket open"]);
    for (const section of ["followups", "pros", "kpis"] as const) {
      expect(slot(section)?.innerHTML).toBe("");
    }
    // The server knows no page's counts: it draws none, so the browser's first draw agrees.
    expect(
      renderToStaticMarkup(createElement(LiveNavBadge, { section: "home", locale: "en" })),
    ).toBe("");
  });

  it("follow the page's counts: a figure changes in place, one that ends goes, a new one comes", async () => {
    await draw({ queue: { count: 3, label: "3 requests waiting" } });
    const badge = slot("queue")?.querySelector("[data-count]");

    await draw({
      queue: { count: 4, label: "4 requests waiting" },
      pros: { count: 2, label: "2 pros waiting" },
    });
    expect([figure("queue"), said("queue")]).toEqual(["4", "4 requests waiting"]);
    // The same badge, so its figure can roll: not one taken away and drawn again.
    expect(slot("queue")?.querySelector("[data-count]")).toBe(badge);
    expect(figure("pros")).toBe("2");

    await draw({ pros: { count: 2, label: "2 pros waiting" } });
    expect(slot("queue")?.innerHTML).toBe("");
    expect(figure("pros")).toBe("2");
  });

  it("lose every count when the page that gave them goes", async () => {
    await draw({ home: { count: 7, label: "7 things need you" } });
    expect(figure("home")).toBe("7");

    await draw(null);
    expect(host.querySelector("[data-count]")).toBeNull();
    expect(host.textContent).toBe("");
  });

  it("are not drawn again for counts that say the same: most reads change nothing", async () => {
    // The page in a root of its own, so that drawing it again draws nothing of the sidebar.
    const pageHost = document.createElement("div");
    const page = createRoot(pageHost);
    const drawn = vi.fn<() => void>();
    const give = (counts: NavCounts) =>
      act(async () => page.render(createElement(PanelCounts, { counts })));
    try {
      await act(async () =>
        root.render(
          createElement(
            Profiler,
            { id: "badge", onRender: drawn },
            createElement(LiveNavBadge, { section: "queue", locale: "en" }),
          ),
        ),
      );
      await give({ queue: { count: 3, label: "3 requests waiting" } });
      expect(host.querySelector(".sr-only")?.textContent).toBe("3 requests waiting");
      const times = drawn.mock.calls.length;

      await give({ queue: { count: 3, label: "3 requests waiting" } });
      expect(drawn).toHaveBeenCalledTimes(times);

      // Its sentence alone is a change (another language): drawn again.
      await give({ queue: { count: 3, label: "3 solicitudes en espera" } });
      expect(drawn.mock.calls.length).toBeGreaterThan(times);
      expect(host.querySelector(".sr-only")?.textContent).toBe("3 solicitudes en espera");
      // And so is its figure alone.
      await give({ queue: { count: 4, label: "3 solicitudes en espera" } });
      expect(host.querySelector("[data-count]")?.getAttribute("data-count")).toBe("4");
    } finally {
      await act(async () => page.unmount());
    }
  });
});
