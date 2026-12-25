import { afterEach, describe, expect, it, vi } from "vitest";

import { toZone } from "./time-zone";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("toZone", () => {
  it.each(["America/New_York", "America/Port-au-Prince", "Etc/GMT+5", "Pacific/Auckland", "UTC"])(
    "takes the name of a zone: %s",
    (name) => {
      expect(toZone(name)).toBe(name);
    },
  );

  it("spells it as Intl does, however the cookie has it", () => {
    expect(toZone("america/NEW_york")).toBe("America/New_York");
  });

  it.each([
    ["no cookie", undefined],
    ["an empty one", ""],
    ["a zone that there is not", "Mars/Olympus"],
    ["the name of an object's own part", "constructor"],
  ])("is UTC for %s", (_what, value) => {
    expect(toZone(value)).toBe("UTC");
  });

  // `Intl` takes an offset, and it reads each of the others before it refuses it.
  it.each([
    ["an offset", "+05:30"],
    ["a short offset", "-03"],
    ["a space before the name", " UTC"],
    ["a line's end after it", "America/New_York\n"],
    ["a control character", "America/New\u0000York"],
    ["a cookie's own signs", "UTC; Path=/"],
    ["an escape", "America%2FNew_York"],
    ["markup", "<b>UTC</b>"],
    ["another alphabet", "\u0410merica/New_York"],
    ["65 characters", "A".repeat(65)],
    ["a huge text", "A".repeat(100_000)],
  ])("is UTC for what can't be a name, and Intl is not asked: %s", (_what, value) => {
    const asked = vi.spyOn(Intl, "DateTimeFormat");
    expect(toZone(value)).toBe("UTC");
    expect(asked).not.toHaveBeenCalled();
  });

  it("asks Intl about a name of 64 characters, the longest it lets by", () => {
    const asked = vi.spyOn(Intl, "DateTimeFormat");
    expect(toZone("A".repeat(64))).toBe("UTC");
    expect(asked).toHaveBeenCalledOnce();
  });
});
