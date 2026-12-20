// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { element } from "@/lib/test-helpers";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const path = vi.hoisted(() => ({ current: "/admin/pros" }));

vi.mock("next/navigation", () => ({ usePathname: () => path.current }));

import PanelTemplate from "./template";

describe("the page enter", () => {
  let root: Root;
  let container: HTMLDivElement;
  const page = (name: string) => element(PanelTemplate, {}, createElement("h1", null, name));
  const wrapper = () => container.firstElementChild;

  beforeEach(() => {
    path.current = "/admin/pros";
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
  });

  it("wraps the page in the run", async () => {
    await act(async () => root.render(page("Pros")));
    expect(wrapper()?.className).toBe("animate-panel-enter");
    expect(wrapper()?.textContent).toBe("Pros");
  });

  // Next makes a template again only when the section changes: from a list to one of its
  // records the same template stays, and the run would not replay.
  it("plays again from a list to one of its records, in the same section", async () => {
    await act(async () => root.render(page("Pros")));
    const list = wrapper();
    path.current = "/admin/pros/2a7d0c4e-1111-4222-8333-944455556666";
    await act(async () => root.render(page("Sam L.")));
    expect(wrapper()).not.toBe(list);
    expect(wrapper()?.className).toBe("animate-panel-enter");
    expect(wrapper()?.textContent).toBe("Sam L.");
  });

  it("does not move a page that only reads its data again", async () => {
    await act(async () => root.render(page("Pros")));
    const list = wrapper();
    await act(async () => root.render(page("Pros, read again")));
    expect(wrapper()).toBe(list);
    expect(wrapper()?.textContent).toBe("Pros, read again");
  });
});
