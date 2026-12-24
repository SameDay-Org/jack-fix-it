// @vitest-environment jsdom
import { act, createElement, type ReactNode, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const { refresh } = vi.hoisted(() => ({ refresh: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh }) }));

import { find } from "./agents-test-helpers";
import { KeptList } from "./kept-list";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const TEXT = { error: "not read", retry: "again" };
const tree = (list: ReactNode) => createElement(KeptList, { list, text: TEXT });
const render = (list: ReactNode) => act(async () => root.render(tree(list)));
/** A row with something open in it. */
function Row({ name }: { name: string }) {
  const [open] = useState(name);
  return createElement("li", null, `${name}, opened as ${open}`);
}
const rows = (name: string) => createElement("ul", null, createElement(Row, { key: "1", name }));

beforeEach(() => {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  refresh.mockReset();
  vi.restoreAllMocks();
});

it("keeps the last list, and what is open in it, when it cannot be read again (#857)", async () => {
  await render(rows("first"));
  expect(host.textContent).toBe("first, opened as first");
  await render(null);
  expect(host.textContent).toBe("not readagainfirst, opened as first");
  // The next one that is read takes its place, and what was open stays open.
  await render(rows("second"));
  expect(host.textContent).toBe("second, opened as first");
  // And it is that one which stays the next time.
  await render(null);
  expect(host.textContent).toBe("not readagainsecond, opened as first");
});

it("says that there is no list when none was ever read, with a way to try again", async () => {
  await render(null);
  expect(host.textContent).toBe("not readagain");
  const retry = find<HTMLAnchorElement>(host, "a");
  // In place, so nothing that is open is lost.
  const press = new MouseEvent("click", { bubbles: true, cancelable: true });
  await act(async () => retry.dispatchEvent(press));
  expect(press.defaultPrevented).toBe(true);
  expect(refresh).toHaveBeenCalledTimes(1);
  // Before the script runs it is a link to the page.
  expect(renderToString(tree(null))).toContain('href="/admin/agents"');
});

it("does not try with no network: the browser would put its own page over what is open", async () => {
  await render(rows("first"));
  await render(null);
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  const press = new MouseEvent("click", { bubbles: true, cancelable: true });
  await act(async () => find(host, "a").dispatchEvent(press));
  expect(press.defaultPrevented).toBe(true);
  expect(refresh).not.toHaveBeenCalled();
  expect(host.textContent).toBe("not readagainfirst, opened as first");
});
