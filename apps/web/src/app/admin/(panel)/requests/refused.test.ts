// @vitest-environment jsdom
// @vitest-environment-options { "url": "http://localhost/admin/requests/r1" }
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { MARK_COOKIE, markOf } from "../agents/mark";
import { keepRefused, useRefusedSince } from "./refused";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mark = () => markOf(document.cookie.split(`${MARK_COOKIE}=`)[1]);
/** Which of them a list with this mark may not offer. */
function Asked({ ids, list }: { ids: string[]; list: number }) {
  return ids.filter(useRefusedSince(list)).join(" ");
}

let root: Root;
let container: HTMLDivElement;
beforeEach(() => {
  container = document.createElement("div");
  root = createRoot(container);
});
afterEach(() => act(() => root.unmount()));

describe("whom the API has refused (#726)", () => {
  it("is heard of at once by a form that nothing else draws again", () => {
    const list = mark();
    act(() => root.render(createElement(Asked, { ids: ["sam", "jo"], list })));
    expect(container.textContent).toBe("");
    act(() => keepRefused("assignee_lacks_permission", "sam"));
    expect(container.textContent).toBe("sam");
    act(() => keepRefused("assignee_not_staff", "jo"));
    expect(container.textContent).toBe("sam jo");
  });

  it("knows each list by when it was asked for: a second refusal counts from its own time", () => {
    const first = mark();
    keepRefused("assignee_lacks_permission", "kim");
    const second = mark();
    expect(second).toBeGreaterThan(first);
    const offered = (list: number) => {
      act(() => root.render(createElement(Asked, { ids: ["kim"], list })));
      return container.textContent === "";
    };
    expect([offered(first), offered(second)]).toEqual([false, true]);
    keepRefused("assignee_lacks_permission", "kim");
    expect([offered(first), offered(second), offered(mark())]).toEqual([false, false, true]);
  });

  it("keeps nobody for a follow-up that goes through, another refusal, or a form with no choice", () => {
    const before = mark();
    keepRefused(null, "lee");
    keepRefused("rate_limited", "lee");
    keepRefused("assignee_not_staff", null);
    expect(mark()).toBe(before);
    act(() => root.render(createElement(Asked, { ids: ["lee"], list: 0 })));
    expect(container.textContent).toBe("");
  });
});
