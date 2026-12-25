import { readdirSync, readFileSync } from "node:fs";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PAGE_WIDTH } from "@/components/panel/detail";
import { FakeCookieJar, RedirectSignal, routeFetch, user } from "@/lib/test-helpers";

import type { Permission } from "./permissions";

const { jar, path } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  path: { current: "/admin" },
}));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => new Headers(),
}));
vi.mock("next/navigation", async () => {
  const { RedirectSignal: Signal } = await import("@/lib/test-helpers");
  return {
    redirect: (url: string) => {
      throw new Signal(url);
    },
    usePathname: () => path.current,
    useSearchParams: () => new URLSearchParams(),
    useRouter: () => ({ push: () => {} }),
  };
});
// next/font runs in Next's compiler only: here a class name stands in for the site's font.
vi.mock("next/font/local", () => ({ default: () => ({ className: "site-font" }) }));
// A badge the open home board fills shows nothing on the server: a marker stands in its place.
vi.mock("./nav-counts", () => ({
  LiveNavBadge: ({ section }: { section: string }) =>
    createElement("i", { "data-live-badge": section }),
}));

import PanelLayout from "./layout";
import { LocalTime } from "./local-time";
import { NavBadge } from "./nav-badge";
import { KEYS_COOKIE } from "./keys";
import { RAIL_COOKIE } from "./rail";
import { decoded, signIn } from "./support/support-test-helpers";
import { ZONE_COOKIE } from "./time-zone";

const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  path.current = "/admin";
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

type Shown = {
  role?: "agent" | "admin" | "customer";
  locale?: string;
  /** What `/v1/admin/followups/summary` answers: the number due, or its refusal. */
  dueToday?: number | "refused";
  /** What `/v1/admin/me` says they may do; it can't be read without. */
  permissions?: Permission[];
  name?: [first: string, last: string];
  children?: ReactNode;
};

async function render({
  role = "agent",
  locale = "en",
  dueToday,
  permissions,
  name,
  children = "page",
}: Shown = {}): Promise<string> {
  const who = user(role, name ? { locale, first_name: name[0], last_name: name[1] } : { locale });
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => Response.json(who),
      ...(permissions && {
        "/v1/admin/me": () => Response.json({ id: who.id, role, permissions }),
      }),
      ...(dueToday === undefined
        ? {}
        : {
            "/v1/admin/followups/summary": () =>
              dueToday === "refused"
                ? Response.json({ error: { code: "permission_required" } }, { status: 403 })
                : Response.json({ due_today: dueToday }),
          }),
    }),
  );
  return decoded(renderToStaticMarkup(await PanelLayout({ children })));
}

const sidebar = (html: string): string => /<aside[^>]*>(.*?)<\/aside>/.exec(html)?.[1] ?? "";
const links = (html: string): string[] =>
  [...sidebar(html).matchAll(/<a [^>]*href="([^"]+)"/g)].map(([, href]) => href);
const current = (html: string): string[] =>
  [...sidebar(html).matchAll(/<a aria-current="page" [^>]*href="([^"]+)"/g)].map(
    ([, href]) => href,
  );
/** A section's link in the sidebar, whole. */
const link = (html: string, href: string): string =>
  new RegExp(`<a [^>]*href="${href}"[^>]*>.*?</a>`).exec(sidebar(html))?.[0] ?? "";

describe("the panel shell", () => {
  it("lets no one without a staff session see it", async () => {
    await expect(render({ role: "customer" })).rejects.toBeInstanceOf(RedirectSignal);
  });

  it("has the page's landmarks in reading order: skip link, navigation, banner, main", async () => {
    const html = await render();
    const order = ['href="#panel-main"', "<aside", "<nav aria-label=", "<header", "<main"].map(
      (mark) => html.indexOf(mark),
    );
    expect(order.every((at) => at >= 0)).toBe(true);
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(html.match(/<main /g)).toHaveLength(1);
    expect(html.match(/<header /g)).toHaveLength(1);
    // The page sits in the one centred width every panel page has, bigger on a wide screen.
    expect(html).toMatch(
      /<main id="panel-main" tabindex="-1" class="flex-1 py-6 outline-none md:py-8"><div data-panel-page="true" class="([^"]*)">page<\/div><\/main>/,
    );
    expect(/<div data-panel-page="true" class="([^"]*)">page/.exec(html)?.[1]).toBe(PAGE_WIDTH);
    expect(html).toMatch(/<a href="#panel-main"[^>]*>Skip to content<\/a>/);
    expect(html).toMatch(/<nav aria-label="Panel"/);
    // The frame carries the language, the panel's motion scope and the site's font.
    expect(html).toMatch(/^<div data-panel="true"[^>]* lang="en" class="site-font /);
  });

  it.each([
    [
      "en",
      ["Work", "People", "Insight"],
      ["Home", "Queue", "Follow-ups", "Pros", "Support", "Disputes", "KPIs"],
    ],
    [
      "es",
      ["Trabajo", "Personas", "Análisis"],
      ["Inicio", "Cola", "Seguimientos", "Profesionales", "Soporte", "Disputas", "Indicadores"],
    ],
  ])("groups the sections by what they are for (%s)", async (locale, groups, sections) => {
    const html = await render({ locale });
    const nav = /<nav aria-label="[^"]+"[^>]*>(.*?)<\/nav>/.exec(html)?.[1] ?? "";
    // Each group is a list named by its heading.
    const lists = [
      ...nav.matchAll(/<p id="(panel-nav-\w+)"[^>]*>([^<]+)<\/p><ul aria-labelledby="([^"]+)"/g),
    ];
    expect(lists.map(([, , heading]) => heading)).toEqual(groups);
    expect(lists.every(([, id, , by]) => id === by)).toBe(true);
    expect(
      nav
        .split("<ul ")
        .slice(1)
        .map((list) => list.match(/<a /g)?.length),
    ).toEqual([3, 3, 1]);
    expect(links(html)).toEqual([
      "/admin",
      "/admin/queue",
      "/admin/followups",
      "/admin/pros",
      "/admin/support",
      "/admin/disputes",
      "/admin/kpis",
    ]);
    for (const [index, href] of links(html).entries()) {
      expect(link(html, href)).toContain(`<span class="truncate">${sections[index]}</span>`);
    }
  });

  it.each([
    ["/admin", "/admin"],
    ["/admin/queue", "/admin/queue"],
    ["/admin/requests/2a7d0c4e-1111-4222-8333-944455556666", "/admin/queue"],
    ["/admin/followups", "/admin/followups"],
    ["/admin/pros/2a7d0c4e-1111-4222-8333-944455556666", "/admin/pros"],
    ["/admin/support/2a7d0c4e-1111-4222-8333-944455556666", "/admin/support"],
    ["/admin/disputes/2a7d0c4e-1111-4222-8333-944455556666", "/admin/disputes"],
    ["/admin/kpis", "/admin/kpis"],
  ])("on %s marks %s as the open section, and no other", async (at, section) => {
    path.current = at;
    expect(current(await render())).toEqual([section]);
  });

  it("gives every section its shortcut key, hidden until g is pressed", async () => {
    const html = await render();
    const keycap = (href: string) =>
      /<kbd class="([^"]*)" aria-hidden="true">(\w)<\/kbd>/.exec(link(html, href));
    expect(links(html).map((href) => keycap(href)?.[2])).toEqual([
      "h",
      "q",
      "f",
      "p",
      "s",
      "d",
      "k",
    ]);
    expect(keycap("/admin")?.[1].split(" ")).toEqual(
      expect.arrayContaining(["hidden", "chord:inline-flex"]),
    );
  });

  it.each([
    ["en", "Agents", "Go to Agents"],
    ["es", "Agentes", "Ir a Agentes"],
  ])(
    "gives the team's page to an admin, and no trace of it to an agent (%s, #857)",
    async (locale, name, goTo) => {
      path.current = "/admin/agents";
      const admin = await render({ role: "admin", locale });
      expect(links(admin)).toEqual([
        "/admin",
        "/admin/queue",
        "/admin/followups",
        "/admin/pros",
        "/admin/support",
        "/admin/disputes",
        "/admin/agents",
        "/admin/kpis",
      ]);
      const own = link(admin, "/admin/agents");
      expect(own).toContain(`<span class="truncate">${name}</span>`);
      expect(own).toMatch(/<kbd [^>]*>a<\/kbd>/);
      expect(current(admin)).toEqual(["/admin/agents"]);
      expect(admin).toMatch(new RegExp(`<span aria-current="page"[^>]*>${name}</span>`));
      expect(admin).toContain(goTo);

      const agent = await render({ role: "agent", locale });
      for (const trace of ["/admin/agents", name]) expect(agent).not.toContain(trace);
    },
  );

  it("lists what an agent may open, by the API's answer: no link and no key to the rest (#726)", async () => {
    const some = await render({ permissions: ["support_chat"], dueToday: 3 });
    expect(links(some)).toEqual(["/admin", "/admin/support", "/admin/disputes", "/admin/kpis"]);
    // Not in the list of shortcuts either, whose keys are the sections' own.
    for (const trace of ["Queue", "Follow-ups", "Pros", "due today"]) {
      expect(some).not.toContain(trace);
    }
    expect(some).toContain("Go to Support");
    // What they may not read is not asked for either: it would be refused on every page.
    const paths = () => fetchMock.mock.calls.map(([url]) => new URL(String(url)).pathname);
    expect(paths()).not.toContain("/v1/admin/followups/summary");

    const asked = fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/v1/admin/me"));
    expect(asked).toHaveLength(1);
    expect(new Headers(asked[0]![1]?.headers).get("authorization")).toMatch(/^Bearer ./);
    // With no answer, what their role could open: the API refuses the rest by itself.
    expect(links(await render())).toContain("/admin/queue");
  });

  it.each([
    ["agent", "en", 3, "3 due today"],
    ["admin", "en", 1, "1 due today"],
    ["agent", "es", 2, "2 para hoy"],
  ] as const)(
    "shows an %s (%s) how many follow-ups are due today, in figures and in words",
    async (role, locale, due, said) => {
      const followups = link(await render({ role, locale, dueToday: due }), "/admin/followups");
      expect(followups).toMatch(
        new RegExp(
          `<span aria-hidden="true" data-count="${due}"[^>]*><span[^>]*>${due}</span></span>`,
        ),
      );
      expect(followups).toContain(`<span class="sr-only">${said}</span>`);
    },
  );

  it("shows no badge when nothing is due, when the API cannot say or refuses (#726), or for a section without a count", async () => {
    for (const due of [0, undefined, "refused"] as const) {
      const html = await render({ dueToday: due });
      expect(links(html)).toContain("/admin/followups");
      expect(html).not.toContain("data-count=");
    }
    // The home's count is the open board's, in the browser: the server draws none.
    expect(link(await render({ dueToday: 4 }), "/admin")).not.toContain("data-count=");
  });

  it("leaves every section without a count of its own a place for the open home board's (#778)", async () => {
    const html = await render({ dueToday: 4 });
    const place = (href: string) => /data-live-badge="([^"]*)"/.exec(link(html, href))?.[1];
    expect(
      ["/admin", "/admin/queue", "/admin/pros", "/admin/support", "/admin/disputes"].map(place),
    ).toEqual(["home", "queue", "pros", "support", "disputes"]);
    // Follow-ups counts for itself on every page: the reader's, due today.
    expect(place("/admin/followups")).toBeUndefined();
    expect(link(html, "/admin/followups")).toContain('data-count="4"');
  });

  it("draws the sidebar as the staff member left it: full, or the icon rail", async () => {
    expect(await render()).toMatch(/^<div data-panel="true" data-rail="off" data-drawer="closed"/);
    cookies.values.set(RAIL_COOKIE, "1");
    expect(await render()).toMatch(/^<div data-panel="true" data-rail="on" data-drawer="closed"/);
    cookies.values.set(RAIL_COOKIE, "0");
    expect(await render()).toMatch(/^<div data-panel="true" data-rail="off"/);
  });

  // WCAG 2.1.4: the single-key shortcuts can be turned off, and the choice survives a reload.
  it("draws the shortcuts' switch as the staff member left it: on unless they turned it off", async () => {
    const state = (html: string) => ({
      frame: /^<div data-panel="true"[^>]* data-keys="(on|off)"/.exec(html)?.[1],
      switches: [...html.matchAll(/<button[^>]*role="switch"[^>]*>/g)].map(
        ([tag]) => /aria-checked="(true|false)"/.exec(tag)?.[1],
      ),
    });
    expect(state(await render())).toEqual({ frame: "on", switches: ["true", "true"] });
    cookies.values.set(KEYS_COOKIE, "0");
    expect(state(await render())).toEqual({ frame: "off", switches: ["false", "false"] });
    cookies.values.set(KEYS_COOKIE, "1");
    expect(state(await render())).toEqual({ frame: "on", switches: ["true", "true"] });
  });

  it("writes a page's times in the zone that the reader's browser left, checked: UTC without one", async () => {
    const children = createElement(LocalTime, { iso: "2026-11-07T14:30:00Z", locale: "en" });
    const shown = async () => /<time [^>]*>([^<]*)</.exec(await render({ children }))?.[1];
    expect(await shown()).toBe("Nov 7, 2026, 2:30 PM UTC");
    cookies.values.set(ZONE_COOKIE, "America/New_York");
    expect(await shown()).toBe("Nov 7, 2026, 9:30 AM EST");
    cookies.values.set(ZONE_COOKIE, "+05:30");
    expect(await shown()).toBe("Nov 7, 2026, 2:30 PM UTC");
  });

  it.each([
    ["en", "Keyboard shortcuts", "On", "Off: letter keys do nothing in the panel."],
    [
      "es",
      "Atajos de teclado",
      "Activados",
      "Desactivados: las teclas de letras no hacen nada en el panel.",
    ],
  ] as const)(
    "has the switch in the account menu and in the list (%s)",
    async (locale, name, on, offHint) => {
      const html = await render({ locale });
      const menu = /<details[^>]*>(.*?)<\/details>/.exec(html)?.[1] ?? "";
      const list = /<dialog[^>]*>(.*?)<\/dialog>/.exec(html)?.[1] ?? "";
      for (const part of [menu, list]) {
        const control = /<button[^>]*role="switch"[^>]*>(.*?)<\/button>/.exec(part);
        expect(control?.[0]).toMatch(/aria-checked="true"/);
        // Its name, then its state in words (never by color alone).
        expect(control?.[1].replace(/<[^>]+>/g, "")).toBe(`${name}${on}`);
      }
      cookies.values.set(KEYS_COOKIE, "0");
      const off = await render({ locale });
      expect(
        off.match(new RegExp(`<p id="[^"]+" role="status"[^>]*>${offHint}</p>`, "g")),
      ).toHaveLength(2);
    },
  );

  it.each([
    ["en", "Keyboard shortcuts"],
    ["es", "Atajos de teclado"],
  ] as const)("has a visible, named way to the list in the top bar (%s)", async (locale, name) => {
    const html = await render({ locale });
    const bar = /<header[^>]*>(.*?)<\/header>/.exec(html)?.[1] ?? "";
    expect(bar).toMatch(
      new RegExp(
        `<button type="button" data-help-open="true" aria-haspopup="dialog" aria-label="${name}"`,
      ),
    );
  });

  // In the sidebar the list was hidden with the closed drawer; in the page it would be out of
  // reach (inert) while the drawer is open. It opens over both.
  it("keeps the list of shortcuts outside the sidebar and outside the page", async () => {
    const html = await render();
    expect(/<aside[^>]*>(.*?)<\/aside>/.exec(html)?.[1]).not.toContain("<dialog");
    expect(/<main[^>]*>(.*?)<\/main>/.exec(html)?.[1]).not.toContain("<dialog");
    expect(html.indexOf("<dialog")).toBeGreaterThan(html.indexOf("</main>"));
  });

  it.each([
    ["agent", "en", "Agent", "Account"],
    ["admin", "en", "Admin", "Account"],
    ["agent", "es", "Agente", "Cuenta"],
    ["admin", "es", "Administrador", "Cuenta"],
  ] as const)("has the account menu of an %s (%s)", async (role, locale, said, account) => {
    const html = await render({ role, locale, name: ["Avery", "Stone"] });
    const menu = /<details[^>]*>(.*?)<\/details>/.exec(html)?.[1] ?? "";
    expect(menu).toContain(`<summary aria-label="${account}: Avery Stone"`);
    expect(menu).toMatch(
      /<p class="[^"]*">Avery Stone<\/p><p class="[^"]*">staff\.probe@example\.com<\/p>/,
    );
    expect(menu).toMatch(new RegExp(`<span class="[^"]*">${said}</span>`));
    // The language of the account is the pressed one; each is named in its own language.
    const pressed = /<button[^>]*aria-pressed="true"[^>]*>([^<]+)<\/button>/.exec(menu)?.[1];
    expect(pressed).toBe(locale === "es" ? "Español" : "English");
    const other =
      /<button type="submit" value="(en|es)" lang="\1" aria-pressed="false"[^>]* name="locale">/;
    expect(other.exec(menu)?.[1]).toBe(locale === "es" ? "en" : "es");
    expect(menu).toMatch(
      /<button type="submit"[^>]*><svg[^>]*aria-hidden="true"[^>]*>.*?<\/svg>(Log out|Cerrar sesión)<\/button>/,
    );
  });

  it("names an account without a name by its email, once", async () => {
    const html = await render();
    expect(html).toContain('<summary aria-label="Account: staff.probe@example.com"');
    expect(html.match(/staff\.probe@example\.com/g)).toHaveLength(3); // the label, the bar, the menu
  });

  it("does not let an 80-character name widen the bar or the menu", async () => {
    const long = "N".repeat(40);
    const html = await render({ name: [long, long] });
    expect(html).toMatch(
      new RegExp(
        `<span aria-hidden="true" class="[^"]*\\btruncate\\b[^"]*">${long} ${long}</span>`,
      ),
    );
    expect(html).toMatch(new RegExp(`<p class="[^"]*\\bbreak-words\\b[^"]*">${long} ${long}</p>`));
  });

  it("names where the reader is in the top bar", async () => {
    path.current = "/admin/pros";
    const html = await render({ locale: "es" });
    expect(html).toMatch(
      /<nav aria-label="Estás aquí"[^>]*><ol[^>]*><li[^>]*><span aria-current="page"[^>]*>Profesionales<\/span>/,
    );
  });

  it("has the toasts' live regions on every page", async () => {
    const html = await render();
    expect(html).toMatch(/<div role="alert"[^>]*><\/div><div role="status"[^>]*><\/div>/);
  });

  it("keeps whatever takes the focus clear of the top bar that stays over the page (WCAG 2.4.11)", async () => {
    const html = await render();
    // The page scrolls under a 56 px bar (`h-14`): its scroll padding is the bar's height.
    expect(html).toMatch(/<header class="sticky top-0 [^"]*\bh-14\b/);
    const frame = /^<div data-panel="true"[^>]*class="([^"]*)"/.exec(html)?.[1]?.split(" ");
    expect(frame).toContain("[html:has(&)]:scroll-pt-14");
  });
});

describe("NavBadge", () => {
  it.each([null, undefined, 0, -1])("renders nothing for %s", (count) => {
    expect(renderToStaticMarkup(createElement(NavBadge, { count, label: "x", locale: "en" }))).toBe(
      "",
    );
  });

  it("shows a count in figures for the eye and in words for a screen reader", () => {
    const html = renderToStaticMarkup(
      createElement(NavBadge, { count: 1250, label: "1250 due today", locale: "en" }),
    );
    expect(html).toMatch(
      /^<span aria-hidden="true" data-count="1250"[^>]*><span[^>]*>1,250<\/span><\/span>/,
    );
    expect(html).toContain('<span class="sr-only">1250 due today</span>');
    // Amber is a fill, with ink on it.
    expect(html).toMatch(/class="[^"]*\bbg-panel-warning\b[^"]*\btext-panel-ink\b/);
  });
});

/** Every page's and kit part's source (not the tests), by its file name. */
function panelSources(): [string, string][] {
  const sources: [string, string][] = [];
  for (const root of [
    new URL("./", import.meta.url),
    new URL("../../../components/panel/", import.meta.url),
  ]) {
    for (const name of readdirSync(root, { recursive: true, encoding: "utf8" })) {
      if (!/\.tsx?$/.test(name) || /\.test\.tsx?$/.test(name)) continue;
      sources.push([name, readFileSync(new URL(name.replaceAll("\\", "/"), root), "utf8")]);
    }
  }
  return sources;
}

/** A class's variants and its utility: `lg:w-[32rem]` is `["lg"]` and `w-[32rem]`. */
function variantsOf(token: string): [string[], string] {
  const parts: string[] = [];
  let depth = 0;
  let start = 0;
  for (let index = 0; index < token.length; index += 1) {
    if (token[index] === "[") depth += 1;
    if (token[index] === "]") depth -= 1;
    if (token[index] === ":" && depth === 0) {
      parts.push(token.slice(start, index));
      start = index + 1;
    }
  }
  return [parts, token.slice(start)];
}

describe("every panel page's width", () => {
  // The layout gives every page one centred width (`PAGE_WIDTH`); a page that capped its own
  // root again would sit narrower than its neighbours, against the sidebar.
  it("is the layout's alone: no page or kit part caps itself at a fixed column", () => {
    const capped = panelSources()
      .filter(([, source]) => /\bmax-w-(3xl|4xl|5xl|6xl|7xl)\b/.test(source))
      .map(([name]) => name);
    expect(capped).toEqual([]);
  });

  // From 1440 px a page is a step bigger (theme/panel.css, "Wide screens"): its spacing and type
  // steps grow, a rem or a px does not. A column, a gap or a margin sized in either would stay
  // put while the text in it grew, and wrap or crowd it.
  it("sizes nothing that applies from 1440 px in rem or px, so all of it grows with the page", () => {
    const fixed: string[] = [];
    for (const [name, source] of panelSources()) {
      for (const token of source.split(/[\s"'`]+/)) {
        if (!/\[[^\]]*\d(\.\d+)?(rem|px)/.test(token)) continue;
        const [variants, utility] = variantsOf(token);
        // Never on a wide screen: a phone's or a tablet's own size.
        if (variants.includes("max-lg")) continue;
        // A shadow is drawn outside its box and takes no room.
        if (utility.startsWith("shadow-")) continue;
        // The top bar is outside the page and keeps its height: what sits under it says so.
        if (utility === "top-[3.5rem]") continue;
        // A margin against the window, not a size in the page.
        const left = utility.replace(/calc\(100(%|vw|dvh)-[\d.]+(rem|px)\)/g, "");
        if (!/\d(\.\d+)?(rem|px)/.test(left)) continue;
        // A track from 1024 px that the same frame replaces from 1280 px.
        const kind = utility.slice(0, utility.indexOf("-["));
        if (variants.join(":") === "lg" && source.includes(`xl:${kind}-`)) continue;
        fixed.push(`${name}: ${token}`);
      }
    }
    expect(fixed).toEqual([]);
  });
});

/**
 * A "use client" file's exports reach a server component as references: a component renders,
 * a constant or a function silently does not (the rail cookie's name was once read as
 * `undefined`). The layout runs on the server, so it takes only components from them.
 */
describe("the layout's imports", () => {
  it("takes only components from client files", () => {
    const here = new URL("./", import.meta.url);
    const source = readFileSync(new URL("layout.tsx", here), "utf8");
    const read = (file: URL): string | null => {
      try {
        return readFileSync(file, "utf8");
      } catch {
        return null;
      }
    };
    const fromClient: string[] = [];
    for (const [, names, from] of source.matchAll(/import \{([^}]+)\} from "(\.[^"]+)";/g)) {
      const code = read(new URL(`${from}.tsx`, here)) ?? read(new URL(`${from}.ts`, here));
      if (!code?.startsWith('"use client"')) continue;
      fromClient.push(...names.split(",").map((name) => name.trim().replace(/^type /, "")));
    }
    expect(fromClient.length).toBeGreaterThan(8);
    expect(fromClient.filter((name) => !/^[A-Z][a-z]/.test(name))).toEqual([]);
  });
});

/** The shell paints with the panel's roles only (docs/design/panel.md), as the kit does. */
describe("the shell's colors", () => {
  it("are panel roles, never a deck token", () => {
    const here = new URL("./", import.meta.url);
    const files = [
      "layout",
      "shell-frame",
      "sidebar",
      "nav-link",
      "nav-badge",
      "nav-progress",
      "shortcuts",
      "breadcrumbs",
      "last-updated",
      "user-menu",
      "template",
    ];
    const deck =
      /\b(bg|text|border|ring|outline|from|via|to|fill|stroke|divide|decoration)-(navy|green|gray|white|black|danger|success|warning)\b/;
    for (const file of files) {
      const source = readFileSync(new URL(`${file}.tsx`, here), "utf8");
      expect(deck.exec(source)?.[0], file).toBeUndefined();
    }
  });
});
