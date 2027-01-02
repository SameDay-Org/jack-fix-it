import { getRedirectError } from "next/dist/client/components/redirect";
import { UnrecognizedActionError } from "next/dist/client/components/unrecognized-action-error";
import { describe, expect, it, vi } from "vitest";

import { orLost } from "./lost-answer";

const form = new FormData();
const lost = (maybe: boolean): string => (maybe ? "may have been done" : "was not done");

describe("an answer that may not reach the browser (#985)", () => {
  it("hands on the action's answer", async () => {
    const action = vi.fn(async (previous: string) => `${previous}, and then`);
    expect(await orLost(action, lost)("before", form)).toBe("before, and then");
    expect(action).toHaveBeenCalledExactlyOnceWith("before", form);
  });

  it.each([
    ["the connection dropped", new TypeError("Failed to fetch"), true],
    ["the server failed", new Error("An unexpected response was received."), true],
    ["the page is older than the deploy", new UnrecognizedActionError("Not found"), false],
  ])("says what is known when %s", async (_, failure, maybe) => {
    const action = () => Promise.reject(failure);
    expect(await orLost(action, lost)("", form)).toBe(lost(maybe));
  });

  it("lets the answer through that is another page: the sign-in", async () => {
    const away = getRedirectError("/admin/login", "push");
    await expect(orLost(() => Promise.reject(away), lost)("", form)).rejects.toBe(away);
  });
});
