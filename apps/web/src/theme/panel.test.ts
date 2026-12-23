import { readdirSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { ROW_LEAVE_MS, ROW_NEW_MS } from "../app/admin/(panel)/(home)/live";

// The panel's roles (panel.css) are deck tokens (tokens.json) or mixes of two of them, and the
// design language (docs/design/panel.md) states what each computes to and how it contrasts.
const TOKENS_PATH = new URL("../../../mobile/src/theme/tokens.json", import.meta.url);
const CSS_PATH = new URL("./panel.css", import.meta.url);
const DOC_PATH = new URL("../../../../docs/design/panel.md", import.meta.url);
const KIT_PATH = new URL("../components/panel/", import.meta.url);

type Rgb = [red: number, green: number, blue: number];

function readTokenColors(): Map<string, Rgb> {
  const parsed: unknown = JSON.parse(readFileSync(TOKENS_PATH, "utf8"));
  if (typeof parsed !== "object" || parsed === null || !("colors" in parsed)) {
    throw new Error("tokens.json has no colors");
  }
  const { colors } = parsed;
  if (typeof colors !== "object" || colors === null) throw new Error("colors is not an object");
  return new Map(
    Object.entries(colors).map(([name, value]) => {
      if (typeof value !== "string" || !/^#[0-9a-f]{6}$/i.test(value)) {
        throw new Error(`token ${name} is not a six-digit hex color`);
      }
      return [name, [1, 3, 5].map((at) => parseInt(value.slice(at, at + 2), 16)) as Rgb];
    }),
  );
}

const css = readFileSync(CSS_PATH, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const tokens = readTokenColors();

const ALIAS = /^var\(--color-([\w-]+)\)$/;
const MIX = /^color-mix\(in srgb, var\(--color-([\w-]+)\) (\d+)%, var\(--color-([\w-]+)\)\)$/;

/** A role's declaration, as written. */
const declared = new Map(
  [...css.matchAll(/--color-(panel-[\w-]+)\s*:\s*([^;]+);/g)].map(([, name, value]) => [
    name,
    value.trim().replace(/\s+/g, " "),
  ]),
);

function token(name: string): Rgb {
  const color = tokens.get(name);
  if (!color) throw new Error(`no deck token named ${name}`);
  return color;
}

/** What a role's declaration computes to, as a browser mixes it in sRGB. */
function computed(role: string): Rgb {
  const value = declared.get(role);
  if (value === undefined) throw new Error(`no role named ${role}`);
  const alias = ALIAS.exec(value);
  if (alias) return token(alias[1]);
  const mix = MIX.exec(value);
  if (!mix) throw new Error(`${role} is neither a deck token nor a mix of two: ${value}`);
  const [first, share, second] = [token(mix[1]), Number(mix[2]) / 100, token(mix[3])];
  return first.map((channel, at) => channel * share + second[at] * (1 - share)) as Rgb;
}

const hex = (color: Rgb): string =>
  `#${color.map((channel) => Math.round(channel).toString(16).padStart(2, "0")).join("")}`.toUpperCase();

/** WCAG 2.1 relative luminance. */
function luminance(color: Rgb): number {
  const [red, green, blue] = color.map((channel) => {
    const value = Math.round(channel) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

/** WCAG 2.1 contrast ratio of two roles. */
function contrast(foreground: string, background: string): number {
  const [light, dark] = [luminance(computed(foreground)), luminance(computed(background))].sort(
    (a, b) => b - a,
  );
  return (light + 0.05) / (dark + 0.05);
}

const doc = readFileSync(DOC_PATH, "utf8");

/** The rows of the table under a heading of the document, as trimmed cells without backticks. */
function table(heading: string): string[][] {
  const start = doc.indexOf(`### ${heading}\n`);
  if (start < 0) throw new Error(`the document has no "${heading}" section`);
  const section = doc.slice(start + 4).split(/\n#{2,3} /)[0];
  return section
    .split("\n")
    .filter((line) => line.startsWith("|"))
    .slice(2) // the header and its rule
    .map((line) =>
      line
        .split("|")
        .slice(1, -1)
        .map((cell) => cell.trim().replaceAll("`", "")),
    );
}

type Pair = { foreground: string; background: string; stated: string; bar: number };

const pairs = (heading: string): Pair[] =>
  table(heading).map(([foreground, background, stated, bar]) => ({
    foreground,
    background,
    stated,
    bar: Number.parseFloat(bar),
  }));

describe("the panel's roles", () => {
  it("are deck tokens or mixes of two of them: the panel adds no color of its own", () => {
    expect(declared.size).toBeGreaterThan(20);
    for (const [role, value] of declared) {
      expect(ALIAS.test(value) || MIX.test(value), `${role}: ${value}`).toBe(true);
      expect(() => computed(role), role).not.toThrow();
    }
  });

  it("leave no literal color anywhere in the panel's theme", () => {
    expect(css).not.toMatch(/#[0-9a-f]{3,8}\b/i);
    expect(css).not.toMatch(/\b(rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(/i);
    // What a shadow or a ring fades into is a token too, or nothing.
    for (const [, into] of css.matchAll(/color-mix\(in srgb, [^,]+, ([^)]+\)?)\)/g)) {
      expect(into).toMatch(/^(transparent|var\(--color-[\w-]+\))$/);
    }
  });

  it("are the ones the design language lists, each with the color it computes to", () => {
    const listed = table("Roles").map(([role, color]) => [role, color]);
    expect(listed).toEqual([...declared.keys()].map((role) => [role, hex(computed(role))]));
  });

  it("are the only colors the kit names: a role, never a deck token", () => {
    const names = readdirSync(KIT_PATH).filter(
      (name) => name.endsWith(".tsx") || (name.endsWith(".ts") && !name.endsWith(".test.ts")),
    );
    expect(names.length).toBeGreaterThan(8);
    const paint = "bg|text|border|ring|outline|from|via|to|fill|stroke|divide|decoration|shadow";
    for (const name of names) {
      const source = readFileSync(new URL(name, KIT_PATH), "utf8");
      const deck = new RegExp(`\\b(${paint})-(${[...tokens.keys()].join("|")})\\b`);
      expect(deck.exec(source)?.[0], name).toBeUndefined();
      for (const [, role] of source.matchAll(new RegExp(`\\b(?:${paint})-(panel-[a-z-]+)`, "g"))) {
        if (role === "panel-overlay") continue; // the shadow of elevation 2
        expect(declared.has(role), `${name}: ${role}`).toBe(true);
      }
    }
  });
});

describe("the panel's contrast", () => {
  it("clears its bar for every pair the design language uses, at the ratio it states", () => {
    const used = pairs("Measured contrast");
    expect(used.length).toBeGreaterThanOrEqual(30);
    for (const { foreground, background, stated, bar } of used) {
      const ratio = contrast(foreground, background);
      expect([3, 4.5], `${foreground} on ${background}`).toContain(bar);
      expect(ratio, `${foreground} on ${background}`).toBeGreaterThanOrEqual(bar);
      expect(`${ratio.toFixed(2)}:1`, `${foreground} on ${background}`).toBe(stated);
    }
  });

  it.each([
    ["panel-ink", ["panel-canvas", "panel-raised", "panel-sunken"]],
    ["panel-muted", ["panel-canvas", "panel-raised", "panel-sunken"]],
    ["panel-nav-ink", ["panel-nav", "panel-nav-raised"]],
    ["panel-nav-muted", ["panel-nav", "panel-nav-raised"]],
    ["panel-control", ["panel-canvas", "panel-raised", "panel-sunken"]],
  ])("measures %s on each surface it sits on", (foreground, surfaces) => {
    const measured = pairs("Measured contrast")
      .filter((pair) => pair.foreground === foreground)
      .map((pair) => pair.background);
    expect(measured).toEqual(expect.arrayContaining(surfaces));
  });

  it("really is under the bar for every pair the design language rules out", () => {
    const ruledOut = pairs("Pairs we do not use");
    expect(ruledOut.length).toBeGreaterThanOrEqual(5);
    for (const { foreground, background, stated, bar } of ruledOut) {
      const ratio = contrast(foreground, background);
      expect(ratio, `${foreground} on ${background}`).toBeLessThan(bar);
      expect(`${ratio.toFixed(2)}:1`, `${foreground} on ${background}`).toBe(stated);
    }
  });
});

describe("the panel's motion", () => {
  it("has keyframes for every run it names", () => {
    const runs = [...css.matchAll(/--animate-(panel-[\w-]+)\s*:\s*([\w-]+) /g)];
    expect(runs.length).toBeGreaterThanOrEqual(5);
    for (const [, name, keyframes] of runs) {
      expect(keyframes, name).toBe(name);
      expect(css, name).toContain(`@keyframes ${keyframes} {`);
    }
  });

  it("stops everything inside the panel under Reduce Motion, with one rule", () => {
    const rule =
      /@media \(prefers-reduced-motion: reduce\) \{([\s\S]*?\})\s*\}/.exec(css)?.[1] ?? "";
    for (const part of [
      "[data-panel]",
      "[data-panel] *",
      "[data-panel] *::before",
      "[data-panel] *::after",
    ]) {
      expect(rule.split(/[,{]/).map((selector) => selector.trim())).toContain(part);
    }
    expect(rule).toContain("animation: none !important;");
    expect(rule).toContain("transition: none !important;");
  });

  // A Tailwind `translate-x` utility sets `translate`, not `transform`: a run on `transform`
  // would add to the block's resting offset and stop short of crossing it.
  it("moves the sheen with the property its resting offset sets", () => {
    const sheen = /@keyframes panel-sheen \{([\s\S]*?\})\s*\}/.exec(css)?.[1] ?? "";
    expect(sheen).toContain("translate: 100% 0;");
    expect(sheen).not.toContain("transform");
    const block = readFileSync(new URL("skeleton.tsx", KIT_PATH), "utf8");
    expect(block).toContain("after:-translate-x-full after:animate-panel-sheen");
  });

  // The board takes a row away, and ends its mark, by its own clock: the two must agree.
  it("opens and closes a row for as long as the board waits for it", () => {
    const open = /--animate-panel-row-open:\s*([^;]+);/.exec(css)?.[1] ?? "";
    const close = /--animate-panel-row-close:\s*([^;]+);/.exec(css)?.[1] ?? "";
    expect(open.replace(/\s+/g, " ")).toBe(
      `panel-row-open ${ROW_LEAVE_MS}ms var(--ease-panel), panel-row ${ROW_NEW_MS}ms var(--ease-panel)`,
    );
    expect(close).toBe(`panel-row-close ${ROW_LEAVE_MS}ms var(--ease-panel) forwards`);
    expect(css).toContain(`--animate-panel-row: panel-row ${ROW_NEW_MS}ms var(--ease-panel);`);
    // Both runs go between nothing and the row's own height, which the board hands over.
    for (const run of ["panel-row-open", "panel-row-close"]) {
      const frames = new RegExp(`@keyframes ${run} \\{([\\s\\S]*?\\})\\s*\\}`).exec(css)?.[1] ?? "";
      // Each property on its own line: "height: 0" is not the end of "min-height: 0".
      const lines = frames.split("\n").map((line) => line.trim());
      expect(lines, run).toContain("height: var(--panel-row-height);");
      expect(lines, run).toContain("height: 0;");
      expect(lines, run).toContain("min-height: 0;");
    }
  });

  it("answers an action in 200 ms at most", () => {
    const enter = /--animate-panel-enter: panel-enter (\d+)ms/.exec(css)?.[1];
    expect(Number(enter)).toBeGreaterThanOrEqual(150);
    expect(Number(enter)).toBeLessThanOrEqual(200);
  });
});

const PAGES_PATH = new URL("../app/admin/(panel)/", import.meta.url);

/** Every source file under a folder, tests left out, with its name. */
function sources(folder: URL): { name: string; source: string }[] {
  return readdirSync(folder, { recursive: true, encoding: "utf8" })
    .map((name) => name.replaceAll("\\", "/"))
    .filter((name) => /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name))
    .map((name) => ({ name, source: readFileSync(new URL(name, folder), "utf8") }));
}

describe("the panel's focus ring", () => {
  // Tailwind v4's `outline-none` sets `--tw-outline-style: none`, and `focus-visible:outline-2`
  // draws with that style: on one element the two leave no outline at all (#780).
  it("is never cancelled by outline-none on the element that draws it", () => {
    const files = [...sources(KIT_PATH), ...sources(PAGES_PATH)];
    expect(files.length).toBeGreaterThan(40);
    let outlined = 0;
    for (const { name, source } of files) {
      for (const [literal] of source.matchAll(/"[^"\n]*"|`[^`]*`|'[^'\n]*'/g)) {
        if (!/(?<![\w:-])focus-visible:outline-(?:\d|\[)/.test(literal)) continue;
        outlined += 1;
        expect(literal, name).not.toMatch(/(?<![\w:-])outline-none\b/);
      }
    }
    // The button and the queue's tabs draw their ring this way.
    expect(outlined).toBeGreaterThanOrEqual(2);
  });
});

describe("the panel on a wide screen", () => {
  const rule = (width: string): string =>
    new RegExp(`@media \\(width >= ${width}\\) \\{\\s*\\[data-panel-page\\] \\{([^}]*)\\}`).exec(
      css,
    )?.[1] ?? "";

  it("makes a page one step bigger from 1440 px and again from 1920 px", () => {
    expect(rule("90rem")).toMatch(/--panel-scale: 1\.0625;/);
    expect(rule("120rem")).toMatch(/--panel-scale: 1\.125;/);
  });

  it("grows every spacing and type step together, and the page's own text", () => {
    const steps: Record<string, string> = {
      "--spacing": "0.25rem",
      "--text-xs": "0.75rem",
      "--text-sm": "0.875rem",
      "--text-base": "1rem",
      "--text-lg": "1.125rem",
      "--text-xl": "1.25rem",
      "--text-2xl": "1.5rem",
      "--text-3xl": "1.875rem",
      "--text-4xl": "2.25rem",
    };
    for (const [step, base] of Object.entries(steps)) {
      expect(rule("90rem"), step).toContain(`${step}: calc(${base} * var(--panel-scale));`);
    }
    expect(rule("90rem")).toContain("font-size: var(--text-base);");
  });

  it("leaves every width under 1440 px as it was: the page's box is set nowhere else", () => {
    const outside = css.replace(
      /@media \(width >= (90|120)rem\) \{\s*\[data-panel-page\] \{[^}]*\}\s*\}/g,
      "",
    );
    expect(outside).not.toContain("data-panel-page");
  });
});
