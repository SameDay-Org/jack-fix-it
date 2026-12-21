import { render } from "@testing-library/react-native";
import {
  allowScreenCaptureAsync,
  disableAppSwitcherProtectionAsync,
  enableAppSwitcherProtectionAsync,
  preventScreenCaptureAsync,
} from "expo-screen-capture";
import { createContext, useContext, useEffect, type EffectCallback } from "react";
import { Platform } from "react-native";

import { useCaptureProtection } from "../useCaptureProtection";

// Each screen has its own focus here, so two instances of one screen can be focused and blurred
// apart, one commit at a time: in the order a router may report them.
jest.mock("expo-router", () => ({
  useFocusEffect: (effect: EffectCallback) => mockRouter.useFocusEffect(effect),
}));
const Focused = createContext(true);
/** React Navigation's focus effect, with the focus of the screen around it. */
function useFocusEffectOfScreen(effect: EffectCallback): void {
  const focused = useContext(Focused);
  useEffect(() => (focused ? effect() : undefined), [focused, effect]);
}
const mockRouter = { useFocusEffect: useFocusEffectOfScreen };

const prevent = jest.mocked(preventScreenCaptureAsync);
const allow = jest.mocked(allowScreenCaptureAsync);
const enable = jest.mocked(enableAppSwitcherProtectionAsync);
const disable = jest.mocked(disableAppSwitcherProtectionAsync);

/** The block on the device, replayed as the library keeps it: on while any key holds it. */
function blockOn(): boolean {
  const calls = [
    ...prevent.mock.calls.map(([key], i) => ({
      key,
      take: true,
      at: prevent.mock.invocationCallOrder[i] ?? 0,
    })),
    ...allow.mock.calls.map(([key], i) => ({
      key,
      take: false,
      at: allow.mock.invocationCallOrder[i] ?? 0,
    })),
  ].sort((a, b) => a.at - b.at);
  const keys = new Set<string | undefined>();
  for (const { key, take } of calls) {
    if (take) keys.add(key);
    else keys.delete(key);
  }
  return keys.size > 0;
}

/** Whether the iOS app switcher blur is on: turned on after it was last turned off. */
function blurOn(): boolean {
  const lastOn = Math.max(0, ...enable.mock.invocationCallOrder);
  const lastOff = Math.max(0, ...disable.mock.invocationCallOrder);
  return lastOn > lastOff;
}

type Place = "front" | "behind" | "gone";

/** One mounted instance of the saved-card sheet: its own focus, its own hold. */
function CardSheet({ place }: { place: Place }) {
  if (place === "gone") return null;
  return (
    <Focused.Provider value={place === "front"}>
      <Holder />
    </Focused.Provider>
  );
}
function Holder() {
  useCaptureProtection("payment-card");
  return null;
}

type Step = [first: Place, second: Place];
const Stack = ({ step: [first, second] }: { step: Step }) => (
  <>
    <CardSheet place={first} />
    <CardSheet place={second} />
  </>
);

let os: jest.ReplaceProperty<typeof Platform.OS>;

beforeEach(() => {
  os = jest.replaceProperty(Platform, "OS", "ios");
  prevent.mockClear();
  allow.mockClear();
  enable.mockReset().mockImplementation(async () => undefined);
  disable.mockReset().mockImplementation(async () => undefined);
});

afterEach(() => os.restore());

describe("two stacked instances of one protected screen (#801)", () => {
  // A second instance pushed over the first, then popped. The router may report the new screen's
  // focus before or after the old one's blur; each step is its own commit.
  const PUSH: Record<string, Step[]> = {
    "the old one blurs first": [
      ["front", "gone"],
      ["behind", "gone"],
      ["behind", "front"],
    ],
    "the new one focuses first": [
      ["front", "gone"],
      ["front", "front"],
      ["behind", "front"],
    ],
  };
  const POP: Record<string, Step[]> = {
    "the top one leaves first": [
      ["behind", "gone"],
      ["front", "gone"],
    ],
    "the one below focuses first": [
      ["front", "front"],
      ["front", "gone"],
    ],
  };

  it.each(Object.keys(PUSH).flatMap((push) => Object.keys(POP).map((pop) => [push, pop] as const)))(
    "push (%s), then pop (%s): blocked whenever one is in front, released once none is",
    async (push, pop) => {
      const steps = [...(PUSH[push] ?? []), ...(POP[pop] ?? []), ["behind", "gone"] as Step];
      const [start, ...rest] = steps;
      if (!start) throw new Error("no steps");
      const view = await render(<Stack step={start} />);
      const seen = [[blockOn(), blurOn()]];
      for (const step of rest) {
        await view.rerender(<Stack step={step} />);
        seen.push([blockOn(), blurOn()]);
      }
      // On exactly while an instance is in front, at every step.
      const inFront = steps.map((step) => step.includes("front"));
      expect(seen).toEqual(inFront.map((front) => [front, front]));
      await view.unmount();
    },
  );

  it("each instance holds its own key", async () => {
    const view = await render(<Stack step={["front", "front"]} />);
    const keys = prevent.mock.calls.map(([key]) => key);
    expect(keys).toHaveLength(2);
    expect(new Set(keys).size).toBe(2);
    expect(keys.every((key) => key?.startsWith("payment-card#"))).toBe(true);
    await view.unmount();
  });
});
