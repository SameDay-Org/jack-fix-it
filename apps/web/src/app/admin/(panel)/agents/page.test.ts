import { createElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";
import { getT } from "@/i18n/server";
import { FakeCookieJar, RedirectSignal, routeFetch, user } from "@/lib/test-helpers";

const { jar } = vi.hoisted(() => ({ jar: { current: null as unknown } }));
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
    notFound: () => {
      throw new Error("not found");
    },
    useRouter: () => ({ refresh: () => undefined }),
  };
});
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

import { classesAt, layout } from "../loading-test-helpers";
import { ACCESS_TOKEN, decoded, requestsTo, signIn } from "../support/support-test-helpers";
import {
  createAgent,
  deactivateAgent,
  reactivateAgent,
  setPermission,
  setTemporaryPassword,
} from "./actions";
import { AgentRow } from "./agent-row";
import { fill, type TeamMember } from "./agents";
import { CreateAgent } from "./create-agent";
import { NAMED } from "./frame";
import { KeptList } from "./kept-list";
import AgentsLayout from "./layout";
import AgentsLoading from "./loading";
import { MARK_COOKIE } from "./mark";
import AgentsPage from "./page";
import { createText, rowText } from "./text";

const TEAM_PATH = "/v1/admin/agents";
const VIEWER = user("admin").id;
const AT = "2026-12-01T10:00:00Z";
const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  const cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

const member = (n: number, extra: Partial<TeamMember> = {}): TeamMember => ({
  id: `3c1e0f3a-2222-4333-8444-00000000000${n}`,
  first_name: `Name${n}`,
  last_name: "Probe",
  email: `name${n}.probe@example.com`,
  role: "agent",
  status: "active",
  created_at: AT,
  invite: null,
  password_state: "own",
  permissions: ["support_chat"],
  ...extra,
});
const TEAM = [
  member(1, { id: VIEWER, role: "admin" }),
  member(2, { role: "admin" }),
  member(3, { password_state: "temporary" }),
  member(4, { status: "suspended", first_name: null, last_name: null, permissions: [] }),
];

/** The API: who asks, and the team; null when it does not answer that. */
function api(staff: TeamMember[] | null, role: "agent" | "admin" = "admin", locale = "en"): void {
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => Response.json(user(role, { locale: locale as "en" | "es" })),
      [TEAM_PATH]: () =>
        staff === null
          ? Response.json({ error: { code: "x" } }, { status: 503 })
          : Response.json({ staff }),
    }),
  );
}
const page = async () => decoded(renderToStaticMarkup(await AgentsPage()));
const loading = async () => decoded(renderToStaticMarkup(await AgentsLoading()));
/** The words of each row, tags and hidden markup aside. */
const rows = (html: string) =>
  [...html.matchAll(/<li .*?<\/li>/gs)].map(([row]) =>
    row
      .replace(/<[^>]+>/g, "|")
      .split("|")
      .map((words) => words.trim())
      .filter(Boolean)
      .join(" | "),
  );

/** The first `type` in what a server component answered, before anything of it is drawn. */
function elementOf<P>(node: ReactNode, type: (props: P) => ReactNode): ReactElement<P> {
  const queue: ReactNode[] = [node];
  while (queue.length > 0) {
    const next = queue.shift();
    if (Array.isArray(next)) queue.push(...(next as ReactNode[]));
    if (!isValidElement<{ children?: ReactNode }>(next)) continue;
    if (next.type === type) return next as unknown as ReactElement<P>;
    queue.push(next.props.children);
  }
  throw new Error(`no ${type.name}`);
}

describe("the team's page (#857)", () => {
  it.each([
    [
      "en",
      en,
      [
        "Name1 Probe | You | Email: | name1.probe@example.com | All permissions (admin) | Role | Admin | Status | Active | Password | Own password",
        "Name2 Probe | Email: | name2.probe@example.com | All permissions (admin) | Role | Admin | Status | Active | Password | Own password",
        "Name3 Probe | Email: | name3.probe@example.com | 1 of 7 permissions | Role | Agent | Status | Active | Password | Temporary | Manage | : Name3 Probe",
        "name4.probe@example.com | Email: | name4.probe@example.com | No permissions | Role | Agent | Status | Deactivated | Password | Own password | Manage | : name4.probe@example.com",
      ],
    ],
    [
      "es",
      es,
      [
        "Name1 Probe | Tú | Correo electrónico: | name1.probe@example.com | Todos los permisos (administrador) | Rol | Administrador | Estado | Activa | Contraseña | Contraseña propia",
        "Name2 Probe | Correo electrónico: | name2.probe@example.com | Todos los permisos (administrador) | Rol | Administrador | Estado | Activa | Contraseña | Contraseña propia",
        "Name3 Probe | Correo electrónico: | name3.probe@example.com | 1 de 7 permisos | Rol | Agente | Estado | Activa | Contraseña | Temporal | Gestionar | : Name3 Probe",
        "name4.probe@example.com | Correo electrónico: | name4.probe@example.com | Sin permisos | Rol | Agente | Estado | Desactivada | Contraseña | Contraseña propia | Gestionar | : name4.probe@example.com",
      ],
    ],
  ] as const)("lists the team as the API orders it, in %s", async (locale, words, expected) => {
    api(TEAM, "admin", locale);
    const html = await page();
    expect(rows(html)).toEqual(expected);
    expect(html).toContain(`>${words.admin.agents.title}</h1>`);
    expect(html).toContain(words.admin.agents.subtitle);
    expect(html).toContain(`>${words.admin.agents.create.open}</button>`);
    expect(html).not.toContain(words.admin.agents.empty.title);
    expect(html).not.toContain(words.admin.agents.loadError);
    // The table's header is for the eye: every row says its facts' names itself.
    expect(html).toMatch(/<div aria-hidden="true" data-part="head"/);

    const asked = requestsTo(fetchMock.mock.calls, TEAM_PATH);
    expect(asked).toHaveLength(1);
    expect(new Headers(asked[0]!.init?.headers).get("authorization")).toBe(
      `Bearer ${ACCESS_TOKEN}`,
    );
  });

  it("gives each press its own action", async () => {
    api(TEAM);
    const shown = await AgentsPage();
    expect(elementOf(shown, CreateAgent).props.create).toBe(createAgent);
    const { actions } = elementOf(elementOf(shown, KeptList).props.list, AgentRow).props;
    expect(actions.setPassword).toBe(setTemporaryPassword);
    expect(actions.setPermission).toBe(setPermission);
    expect(actions.deactivate).toBe(deactivateAgent);
    expect(actions.reactivate).toBe(reactivateAgent);
  });

  it("says when the team was asked for: what is done while it is read may not be in it (#885)", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const asked = Date.now();
    api(TEAM);
    const answers = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((input, init) => {
      if (new URL(String(input)).pathname === TEAM_PATH) vi.setSystemTime(asked + 40);
      return answers(input, init);
    });
    const { list } = elementOf(await AgentsPage(), KeptList).props;
    expect(Date.now()).toBe(asked + 40);
    expect(elementOf(list, AgentRow).props.readAt).toBe(asked);
  });

  it.each([
    ["1790000000000", 1790000000000],
    [undefined, 0],
    ["12x", 0],
  ])("hands back the mark that the request carried: %s is %d (#726)", async (cookie, mark) => {
    api(TEAM);
    if (cookie !== undefined) (jar.current as FakeCookieJar).set(MARK_COOKIE, cookie);
    const { list } = elementOf(await AgentsPage(), KeptList).props;
    expect(elementOf(list, AgentRow).props.mark).toBe(mark);
  });

  it("draws the next list in the same rows: one may have a password on screen (#885)", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    api(TEAM);
    /** What React keeps a row by, and all that is around it: the kind and the key of each element. */
    const places = async () => {
      const found: [unknown, string | null][] = [];
      const walk = (node: ReactNode): void => {
        if (Array.isArray(node)) return (node as ReactNode[]).forEach(walk);
        if (!isValidElement<{ children?: ReactNode; list?: ReactNode }>(node)) return;
        found.push([node.type, node.key]);
        walk(node.props.list);
        walk(node.props.children);
      };
      walk(await AgentsPage());
      return found;
    };
    const before = await places();
    expect(before).toContainEqual(["li", TEAM[2]!.id]);
    vi.setSystemTime(Date.now() + 1000);
    const since = { status: "suspended", password_state: "temporary_expired" } as const;
    api(TEAM.map((one) => ({ ...one, ...since })));
    expect(await places()).toEqual(before);
  });

  it("is no page to an agent, whichever way it is asked for, and the team is never read", async () => {
    api(TEAM, "agent");
    await expect(AgentsPage()).rejects.toThrow("not found");
    await expect(AgentsLayout({ children: "the page" })).rejects.toThrow("not found");
    expect(requestsTo(fetchMock.mock.calls, TEAM_PATH)).toHaveLength(0);
  });

  it("is an admin's: the segment lets them through", async () => {
    api(TEAM);
    const shown = await AgentsLayout({ children: createElement("p", null, "the page") });
    expect(renderToStaticMarkup(createElement("div", null, shown))).toBe(
      "<div><p>the page</p></div>",
    );
  });

  it("asks someone who is not signed in to sign in", async () => {
    api(TEAM);
    jar.current = new FakeCookieJar();
    await expect(AgentsPage()).rejects.toBeInstanceOf(RedirectSignal);
    await expect(AgentsLayout({ children: null })).rejects.toBeInstanceOf(RedirectSignal);
  });

  it.each([
    ["en", en],
    ["es", es],
  ] as const)(
    "says that the team could not be read, with a way to retry (%s)",
    async (locale, { admin }) => {
      api(null, "admin", locale);
      const html = await page();
      expect(html).toContain(admin.agents.loadError);
      expect(html).toMatch(new RegExp(`<a href="/admin/agents"[^>]*>${admin.agents.retry}</a>`));
      // A list that was not read is not an empty one, and an agent can still be made.
      expect(html).not.toContain(admin.agents.empty.title);
      expect(html).toContain(`>${admin.agents.create.open}</button>`);
    },
  );

  it.each([
    ["en", en],
    ["es", es],
  ] as const)("says what to do when there is no agent yet (%s)", async (locale, { admin }) => {
    api(TEAM.slice(0, 2), "admin", locale);
    const html = await page();
    expect(html).toContain(admin.agents.empty.title);
    expect(html).toContain(admin.agents.empty.body);
    // It names the button by the button's own words.
    expect(admin.agents.empty.body).toContain(admin.agents.create.open);
    expect(rows(html)).toHaveLength(2);
  });
});

describe("the words of the page", () => {
  it.each([
    [
      en,
      "The agent logs in with this address. No email is sent now.",
      "Use a real mailbox of the agent or of the company. If the agent later forgets the password, the reset code is sent to this address.",
    ],
    [
      es,
      "El agente entra con este correo. Ahora no se envía ningún correo.",
      "Usa un buzón real del agente o de la empresa. Si más adelante el agente olvida la contraseña, el código para restablecerla se enviará a este correo.",
    ],
  ])("say what the address is for, as it was agreed word for word", ({ admin }, help, mailbox) => {
    expect(admin.agents.create.emailHelp).toBe(help);
    expect(admin.agents.mailbox).toBe(mailbox);
  });

  it.each([
    [
      en,
      "Share it with the agent safely. They must choose their own password at the first login.",
      "{{name}} is signed out everywhere and must choose a new password at the next login.",
      "{{name}} is deactivated: this password won't sign them in. Reactivate the account with a different one.",
      "This password no longer works: {{name}} chose their own, or it expired.",
      "This password may not be the one that works for {{name}}. To share one, set a new temporary password.",
      "{{name}} is signed out everywhere and can't sign in until reactivated.",
      "{{name}} will sign in with the temporary password you set here, then must choose their own. Any password from before stops working, and their old sessions don't come back.",
    ],
    [
      es,
      "Compártela con el agente de forma segura. Tendrá que elegir su propia contraseña la primera vez que ingrese.",
      "{{name}} saldrá de todas sus sesiones y tendrá que elegir una nueva contraseña la próxima vez que ingrese.",
      "La cuenta de {{name}} está desactivada: esta contraseña no le servirá para ingresar. Reactiva la cuenta con otra.",
      "Esta contraseña ya no sirve: {{name}} eligió la suya, o esta venció.",
      "Puede que esta contraseña no sea la que le sirve a {{name}}. Para compartir una, pon una nueva contraseña temporal.",
      "{{name}} saldrá de todas sus sesiones y no podrá ingresar hasta que reactives la cuenta.",
      "{{name}} ingresará con la contraseña temporal que pongas aquí y después tendrá que elegir la suya. Cualquier contraseña de antes deja de servir y sus sesiones anteriores no vuelven.",
    ],
  ])("say what each press will do (#857's sentences, and #885's)", ({ admin }, ...sentences) => {
    const { create, setPassword, deactivate, reactivate } = admin.agents;
    const { effect, off, over, maybeOver } = setPassword;
    const handover = [off, over, maybeOver];
    const effects = [create.share, effect, ...handover, deactivate.effect, reactivate.effect];
    expect(effects).toEqual(sentences);
  });

  it.each(["en", "es"] as const)("leave no place unfilled (%s)", async (locale) => {
    const t = await getT(locale);
    const words = JSON.stringify([createText(t), rowText(t)]);
    expect(words).toContain("{{");
    expect(fill(words, "Ana Pérez", 12)).not.toContain("{{");
  });
});

describe("while the team is being read", () => {
  it.each([
    ["en", en],
    ["es", es],
  ] as const)(
    "the page's title is there, and a screen reader hears that it loads (%s)",
    async (locale, { admin }) => {
      api(TEAM, "admin", locale);
      const html = await loading();
      expect(html).toMatch(/<div aria-busy="true"/);
      expect(html).toContain(`>${admin.agents.title}</h1>`);
      expect(html).toContain(`<p role="status" class="sr-only">${admin.agents.loading}</p>`);
      // Nothing to press, and its placeholders are not read out.
      expect(html).not.toMatch(/<(a|button|input) /);
      expect(html).toMatch(/<div aria-hidden="true" data-part="list"/);
      // It asks the API who this is, and nothing else.
      expect(requestsTo(fetchMock.mock.calls, TEAM_PATH)).toHaveLength(0);
    },
  );

  it("is laid out as the page it turns into", async () => {
    api(TEAM);
    const [shown, waiting] = [await page(), await loading()];
    const part = (name: string) => new RegExp(`<div [^>]*data-part="${name}"[^>]*>`);
    for (const box of [/^<div[^>]*>/, part("list"), /<ul[^>]*>/, /<li[^>]*>/]) {
      expect(layout(classesAt(waiting, box)), String(box)).toEqual(layout(classesAt(shown, box)));
    }
    for (const name of ["head", "facts", "manage"]) {
      expect(layout(classesAt(waiting, part(name))), name).toEqual(
        layout(classesAt(shown, part(name))),
      );
    }
    // The name's line is as tall with the viewer's badge as without it.
    for (const html of [shown, waiting]) expect(html).toContain(`class="${NAMED}`);
    // The oldest account is an admin's, so it has no button in either.
    const buttons = [shown, waiting].map((html) =>
      [...html.matchAll(/<li .*?<\/li>/gs)].map(([row]) => part("manage").test(row)),
    );
    expect(buttons.map(([first]) => first)).toEqual([false, false]);
    expect(buttons[1]!.slice(1)).toEqual([true, true, true, true]);
  });
});
