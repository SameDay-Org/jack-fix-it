// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";

const { logout } = vi.hoisted(() => ({ logout: vi.fn(async () => undefined) }));
vi.mock("../logout/actions", () => ({ logout }));

import { LogoutForm } from "./logout-form";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("signs out at the first press, once its script runs", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(createElement(LogoutForm, { label: "Log out" })));

  const button = host.querySelector("button")!;
  expect(button.textContent).toBe("Log out");
  expect(button.disabled).toBe(false);
  expect(logout).not.toHaveBeenCalled();
  await act(async () => button.click());
  expect(logout).toHaveBeenCalledTimes(1);

  await act(async () => root.unmount());
  host.remove();
});
