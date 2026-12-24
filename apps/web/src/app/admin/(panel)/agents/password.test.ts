import { afterEach, describe, expect, it, vi } from "vitest";

import { ALPHABET, GENERATED_LENGTH, generatePassword } from "./password";

afterEach(() => vi.restoreAllMocks());

/** Makes the browser's random source give these bytes, call after call, then zeros. */
function bytes(...draws: number[][]): void {
  vi.spyOn(crypto, "getRandomValues").mockImplementation((array) => {
    (array as Uint8Array).set(draws.shift() ?? []);
    return array;
  });
}

describe("a generated temporary password (#857)", () => {
  it("has 16 characters, all of them from an alphabet with nothing that looks alike", () => {
    expect(new Set(ALPHABET).size).toBe(ALPHABET.length);
    expect(ALPHABET).toMatch(/^[A-Za-z2-9]{56}$/);
    expect(ALPHABET).not.toMatch(/[0Oo1lI]/);
    for (let run = 0; run < 200; run += 1) {
      const password = generatePassword();
      expect(password).toHaveLength(GENERATED_LENGTH);
      expect([...password].every((character) => ALPHABET.includes(character))).toBe(true);
    }
    expect(GENERATED_LENGTH).toBe(16);
  });

  it("comes from the browser's cryptographic source, and never from Math.random", () => {
    const crypto = vi.spyOn(globalThis.crypto, "getRandomValues");
    const guess = vi.spyOn(Math, "random");

    const made = new Set(Array.from({ length: 50 }, generatePassword));

    expect(made.size).toBe(50);
    expect(crypto.mock.calls.length).toBeGreaterThanOrEqual(50);
    expect(guess).not.toHaveBeenCalled();
  });

  it("draws again the bytes that would favor the first characters", () => {
    // 256 is not a multiple of 56: the bytes from 224 up stand for A to f a fifth time.
    bytes([255, 224, 223, 0, 56, 55, ...Array<number>(10).fill(1)]);

    // 223 and 55 are the last character, 0 and 56 the first; the two that were dropped are
    // made up for with the next draw's zeros.
    expect(generatePassword()).toBe(`9AA9${"B".repeat(10)}AA`);
  });

  it("keeps drawing until it is long enough", () => {
    bytes(Array<number>(16).fill(255), Array<number>(16).fill(240), Array<number>(16).fill(24));

    expect(generatePassword()).toBe(ALPHABET[24]!.repeat(16));
  });

  it("reaches every character of the alphabet", () => {
    const seen = new Set(Array.from({ length: 1000 }, generatePassword).join(""));
    expect([...seen].sort()).toEqual([...ALPHABET].sort());
  });
});
