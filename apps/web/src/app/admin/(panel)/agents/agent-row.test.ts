// @vitest-environment jsdom
// @vitest-environment-options { "url": "http://localhost/admin/agents" }
import { UnrecognizedActionError } from "next/dist/client/components/unrecognized-action-error";
import { act, Component, createElement, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { refresh } = vi.hoisted(() => ({ refresh: vi.fn() }));
vi.mock("next/navigation", async (original) => ({
  ...(await original<typeof import("next/navigation")>()),
  useRouter: () => ({ refresh }),
}));

import { type AgentActions, AgentRow } from "./agent-row";
import {
  type Act,
  alerts,
  buttonIn,
  changeable,
  clipboard,
  described,
  escape,
  find,
  held,
  KEYS,
  markAt,
  now,
  ok,
  OTHER,
  PERSON,
  press,
  pressInSafari,
  refusedWith,
  slowClipboard,
  submissions,
  type,
  TYPED,
  whereIs,
} from "./agents-test-helpers";
import type { AgentError, Person } from "./agents";
import { type Permission, PERMISSIONS } from "../permissions";
import { keepDoubts } from "./doubts";
import { MARK_COOKIE } from "./mark";
import { rowText } from "./text";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
/** The page these tests run in, as Vitest hands it over. */
declare const jsdom: { reconfigure(settings: { url: string }): void };

const TEXT = rowText(KEYS);
const NAME = PERSON.name;
const OFF: Person = { ...PERSON, active: false };
/** The account once an admin has set its password, as any list says it from then on. */
const SET: Person = { ...PERSON, password: "temporary" };

type Action = Act<[agentId: string, form: FormData], true>;
const actions = {
  setPassword: vi.fn() as Action,
  setPermission: vi.fn() as Act<[string, Permission, boolean], Permission[]>,
  deactivate: vi.fn() as Action,
  reactivate: vi.fn() as Action,
} satisfies AgentActions;

const caught = vi.fn<(error: unknown) => void>();
class Boundary extends Component<{ children?: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError = () => ({ failed: true });
  override componentDidCatch(error: unknown): void {
    caught(error);
  }
  override render(): ReactNode {
    return this.state.failed ? "another page" : this.props.children;
  }
}

let host: HTMLDivElement;
let root: Root;
let sent: ReturnType<typeof submissions>;
/** The list that was read at `readAt`, drawn now: each read brings people of its own. */
const draw = (readAt: number, ...people: Person[]) =>
  act(async () => {
    const mark = markAt(readAt);
    const rows = people.map((person) => {
      const props = { person: { ...person }, readAt, mark, actions, text: TEXT };
      const row = createElement(AgentRow, props);
      return createElement("li", { key: person.id }, row);
    });
    root.render(createElement(Boundary, null, createElement("ul", null, rows)));
  });
/** The list as it was just read. */
const read = (...people: Person[]) => draw(now(), ...people);

beforeEach(() => {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  sent = submissions();
});
afterEach(async () => {
  sent.stop();
  expect(sent.byTheBrowser).not.toHaveBeenCalled();
  await act(async () => root.unmount());
  host.remove();
  for (const mock of [...Object.values(actions), caught, refresh]) mock.mockReset();
  for (const { id } of [PERSON, OTHER]) keepDoubts(id, () => []);
  document.cookie = `${MARK_COOKIE}=; Path=/admin/agents; Max-Age=0`;
  jsdom.reconfigure({ url: "http://localhost/admin/agents" });
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const facts = () =>
  [...find(host, '[data-part="facts"]').children].map((fact) =>
    [...fact.childNodes].map((node) => node.textContent),
  );
const badges = () =>
  [...host.querySelectorAll('[data-part="facts"] .rounded-pill')].map((badge) => [
    badge.textContent,
    /bg-panel-(\S+)/.exec(badge.className)?.[1],
  ]);
const manage = () => buttonIn(host, "manage");
const manageable = () => host.querySelector('[data-part="manage"] button') !== null;
const opened = () => host.querySelector<HTMLElement>('[data-part="open"]');
const heading = () => find(host, "h2");
const password = () => find<HTMLInputElement>(host, '[name="temporary_password"]');
const reason = () => find<HTMLTextAreaElement>(host, '[name="reason"]');
const submit = () => find<HTMLButtonElement>(host, '[type="submit"]');
const said = () => [...host.querySelectorAll('[role="status"]')].at(-1)?.textContent;
/** What the menu offers beside the switches, or the prompt that is open in its place. */
const offered = () =>
  [...opened()!.querySelectorAll("button:not([role=switch])")].map((button) => button.textContent);
const switches = () => [...host.querySelectorAll<HTMLButtonElement>("[role=switch]")];
const toggle = (permission: Permission) => switches()[PERMISSIONS.indexOf(permission)]!;
/** Each switch that is on, by its permission. */
const on = () => PERMISSIONS.filter((one) => toggle(one).getAttribute("aria-checked") === "true");

/** Opens a step from the row's button. */
async function open(
  step: "setPassword" | "deactivate" | "reactivate",
  row: ParentNode = host,
): Promise<void> {
  await press(buttonIn(row, "manage"));
  await press(buttonIn(find(row, '[data-part="open"]'), `${step}.action`));
}
/** The two steps that set a password and hand it over, each with someone it is for. */
const SETS = [
  ["setPassword", PERSON],
  ["reactivate", OFF],
] as const;
/** A row read, with a new password for its agent just set and on screen. */
async function given(
  person: Person = PERSON,
  step: "setPassword" | "reactivate" = "setPassword",
): Promise<void> {
  await read(person);
  await open(step);
  await type(password(), TYPED);
  actions[step].mockResolvedValueOnce(ok(true));
  await press(submit());
}

describe("a person's line (#857)", () => {
  it("says who it is and their facts, each with its name", async () => {
    await read(PERSON);
    expect(host.textContent).toContain(`${NAME}columns.email: ${PERSON.email}`);
    expect(facts()).toEqual([
      ["columns.role", "admin.roles.agent"],
      ["columns.status", "status.active"],
      ["columns.password", "passwords.own"],
    ]);
    // A team that is well shows no color.
    expect(badges()).toEqual([]);
    expect(host.textContent).not.toContain("you");
  });

  it.each<[string, Partial<Person>, [string, string | undefined][]]>([
    ["a temporary password", { password: "temporary" }, [["passwords.temporary", "info-soft"]]],
    [
      "one that ran out",
      { password: "temporary_expired" },
      [["passwords.temporary_expired", "warning"]],
    ],
    [
      "an invite not used yet",
      { password: "invite_pending" },
      [["passwords.invite_pending", "info-soft"]],
    ],
    [
      "an invite that ran out",
      { password: "invite_expired" },
      [["passwords.invite_expired", "warning"]],
    ],
    ["no password at all", { password: "none" }, [["passwords.none", "warning"]]],
    // Off: that is the one thing to see, and its password asks nothing of anyone meanwhile.
    [
      "an account that is off",
      { active: false, password: "temporary_expired" },
      [["status.off", "raised"]],
    ],
  ])("marks %s, and nothing else", async (_, changed, marks) => {
    await read({ ...PERSON, ...changed });
    expect(badges()).toEqual(marks);
    if (changed.password) expect(host.textContent).toContain(`passwords.${changed.password}`);
  });

  it("says which one is the viewer, and offers nothing on an account that is not an agent's", async () => {
    await read({ ...PERSON, role: "admin", own: true, manageable: false });
    expect(find(host, "p").textContent).toBe(`${NAME}you`);
    expect(host.querySelector("button")).toBeNull();
  });
});

describe("what an admin may do", () => {
  it("opens under the line from one button, which closes it too", async () => {
    await read(PERSON);
    // Without the colon, Spanish would ask for an "a" before the name.
    expect(manage().textContent).toBe(`manage: ${NAME}`);
    expect(manage().getAttribute("aria-expanded")).toBe("false");
    expect(manage().hasAttribute("aria-controls")).toBe(false);

    manage().focus();
    await press(manage());
    expect(manage().getAttribute("aria-expanded")).toBe("true");
    expect(document.getElementById(manage().getAttribute("aria-controls")!)).toBe(opened());
    expect(offered()).toEqual(["setPassword.action", "deactivate.action"]);

    await press(manage());
    expect(opened()).toBeNull();
    expect(document.activeElement).toBe(manage());
  });

  it("only turns an account that is off on: that is when it gets a new password (#885)", async () => {
    await read(OFF);
    await press(manage());
    expect(offered()).toEqual(["reactivate.action"]);
    // Whichever is true by now, open as it is.
    await read(PERSON);
    expect(offered()).toEqual(["setPassword.action", "deactivate.action"]);
    await read(OFF);
    expect(offered()).toEqual(["reactivate.action"]);
  });

  it.each([...SETS, ["deactivate", PERSON]] as const)(
    "%s: says what it does and to whom before anything is sent, and leaves without a trace",
    async (step, person) => {
      await read(person);
      for (const leave of [
        () => press(buttonIn(host, "cancel")),
        () => escape(document.activeElement!),
        () => press(manage()),
      ]) {
        await open(step);
        // Read out as it opens: the question, then what will happen.
        expect(document.activeElement).toBe(heading());
        expect(heading().textContent).toBe(`${step}.title ${NAME}`);
        expect(described(heading())).toEqual([`${step}.effect ${NAME}`]);
        expect(find(host, "form").getAttribute("aria-labelledby")).toBe(heading().id);

        await leave();
        expect(opened()).toBeNull();
        expect(document.activeElement).toBe(manage());
      }
      for (const action of Object.values(actions)) expect(action).not.toHaveBeenCalled();
      expect(refresh).not.toHaveBeenCalled();
    },
  );

  it("a press while the answer is awaited neither closes the step nor sends it twice", async () => {
    await read(PERSON);
    await open("deactivate");
    const answer = held(actions.deactivate);
    await press(submit());

    expect(submit().textContent).toBe("saving");
    expect(submit().disabled).toBe(false);
    expect(reason().readOnly).toBe(true);
    for (const button of [submit(), buttonIn(host, "cancel"), manage()]) {
      expect(button.getAttribute("aria-disabled")).toBe("true");
      await press(button);
    }
    await escape(reason());
    expect(opened()).not.toBeNull();
    expect(actions.deactivate).toHaveBeenCalledTimes(1);

    await answer(ok(true));
    expect(opened()).toBeNull();
    expect(manage().hasAttribute("aria-disabled")).toBe(false);
  });
});

describe("what an agent may do in the panel (#726)", () => {
  const granted = () => find(host, '[data-part="granted"]').textContent;

  it("is a number on the row, or everything for an admin, who has no switch: nobody can lock one out", async () => {
    await read(PERSON);
    expect(granted()).toBe("permissions.some 2 7");
    await read({ ...PERSON, permissions: [] });
    expect(granted()).toBe("permissions.none");
    const ADMIN: Person = { ...PERSON, role: "admin", permissions: PERMISSIONS, manageable: false };
    for (const admin of [ADMIN, { ...ADMIN, own: true }]) {
      await read(admin);
      expect(granted()).toBe("permissions.all");
      expect(manageable()).toBe(false);
      expect(switches()).toEqual([]);
    }
  });

  it.each([PERSON, OFF])(
    "has a switch for each one, whether the account is on or off",
    async (person) => {
      await read(person);
      await press(manage());
      expect(switches().map((one) => [one.firstChild!.textContent, ...described(one)])).toEqual(
        PERMISSIONS.map((one) => [`permissions.names.${one}`, `permissions.hints.${one}`]),
      );
      expect(on()).toEqual(["manage_requests", "approve_pros"]);
      // The state in words too, never by color alone.
      expect(toggle("approve_pros").textContent).toMatch(/permissions\.on$/);
      expect(toggle("support_chat").textContent).toMatch(/permissions\.off$/);
      const list = find(opened()!, "section");
      expect(document.getElementById(list.getAttribute("aria-labelledby")!)?.textContent).toBe(
        `permissions.title: ${NAME}`,
      );
    },
  );

  it("is asked for once, shows as asked while it is saved, and is then what the API says", async () => {
    await read(PERSON);
    await press(manage());
    const answer = held(actions.setPermission);
    await press(toggle("approve_pros"));
    expect(on()).toEqual(["manage_requests"]);
    expect(toggle("approve_pros").textContent).toMatch(/saving$/);
    expect(toggle("approve_pros").getAttribute("aria-disabled")).toBe("true");
    // Not saved yet: the row still says what is so.
    expect(granted()).toContain("2 7");

    // The row stays open for what comes of it, and no press is sent twice.
    await press(toggle("approve_pros"));
    for (const button of [manage(), ...opened()!.querySelectorAll("button:not([role=switch])")]) {
      expect(button.getAttribute("aria-disabled")).toBe("true");
      await press(button as HTMLButtonElement);
    }
    await escape(toggle("approve_pros"));
    expect(actions.setPermission.mock.calls).toEqual([[PERSON.id, "approve_pros", false]]);

    // Another admin has turned one more on: the answer is all the agent has.
    await answer(ok(["manage_requests", "resolve_disputes"]));
    expect(on()).toEqual(["manage_requests", "resolve_disputes"]);
    expect(toggle("approve_pros").textContent).toMatch(/permissions\.off$/);
    expect(toggle("approve_pros").hasAttribute("aria-disabled")).toBe(false);
    expect(alerts(host)).toEqual([]);
    await press(manage());
    expect(opened()).toBeNull();
  });

  it("several can be pressed one after the other: each waits for its own answer", async () => {
    await read(PERSON);
    await press(manage());
    const first = held(actions.setPermission);
    await press(toggle("support_chat"));
    const second = held(actions.setPermission);
    await press(toggle("manage_requests"));
    expect(on()).toEqual(["approve_pros", "support_chat"]);

    // The first answer is from before the second change: that one still shows as it was asked.
    await first(ok(["approve_pros", "manage_requests", "support_chat"]));
    expect(on()).toEqual(["approve_pros", "support_chat"]);
    expect(toggle("manage_requests").textContent).toMatch(/saving$/);
    await press(manage());
    expect(opened()).not.toBeNull();

    toggle("manage_requests").focus();
    await second(ok(["approve_pros", "support_chat"]));
    expect(on()).toEqual(["approve_pros", "support_chat"]);
    expect(document.activeElement).toBe(toggle("manage_requests"));
    await press(manage());
    expect(opened()).toBeNull();
  });

  it.each(["forbidden", "unavailable"] as const)(
    "goes back when it is refused (%s), and says why until the next press",
    async (error) => {
      await read(PERSON);
      await press(manage());
      actions.setPermission.mockResolvedValueOnce(refusedWith(error));
      await press(toggle("approve_pros"));
      expect(on()).toEqual(["manage_requests", "approve_pros"]);
      expect(alerts(host)).toEqual([`errors.${error}`]);
      expect(toggle("approve_pros").closest("li")!.contains(find(host, '[role="alert"]'))).toBe(
        true,
      );
      // A list that is read meanwhile does not take the reason away, unless another admin has
      // made that change.
      await read(PERSON);
      expect(alerts(host)).toEqual([`errors.${error}`]);
      await read({ ...PERSON, permissions: ["manage_requests"] });
      expect(alerts(host)).toEqual([]);

      actions.setPermission.mockResolvedValueOnce(refusedWith(error));
      await press(toggle("approve_pros"));
      expect(alerts(host)).toEqual([`errors.${error}`]);
      const answer = held(actions.setPermission);
      await press(toggle("approve_pros"));
      expect(alerts(host)).toEqual([]);
      await answer(ok(["manage_requests", "approve_pros"]));
      expect(on()).toEqual(["manage_requests", "approve_pros"]);
    },
  );

  it("is in doubt with no answer, until the API says that the change was made", async () => {
    const lost = async () => {
      actions.setPermission.mockResolvedValueOnce(refusedWith("unconfirmed"));
      await press(toggle("approve_pros"));
      expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
    };
    await read(PERSON);
    await press(manage());
    // Another change's answer, or a list, has it: pressing again would then undo it.
    await lost();
    actions.setPermission.mockResolvedValueOnce(ok(["manage_requests", "support_chat"]));
    await press(toggle("support_chat"));
    expect(on()).toEqual(["manage_requests", "support_chat"]);
    expect(alerts(host)).toEqual([]);
    await read(PERSON);
    await lost();
    await read({ ...PERSON, permissions: ["manage_requests"] });
    expect(on()).toEqual(["manage_requests"]);
    expect(alerts(host)).toEqual([]);

    // The list is read again when the row is closed, not under what may be open in another.
    await lost();
    expect(refresh).not.toHaveBeenCalled();
    await press(manage());
    expect(refresh).toHaveBeenCalled();
  });

  it("stays in doubt when what comes after it does not have the change, a list from before it too", async () => {
    await read(PERSON);
    await press(manage());
    const first = held(actions.setPermission);
    await press(toggle("support_chat"));
    const second = held(actions.setPermission);
    await press(toggle("approve_pros"));
    // The first answer brings a list, which Next draws once the second request has ended.
    const HAS = [...PERSON.permissions, "support_chat"] as Permission[];
    await first(ok(HAS));
    const readBefore = now();
    await second(refusedWith("unconfirmed"));
    await draw(readBefore, { ...PERSON, permissions: HAS });
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
    expect(on()).toContain("approve_pros");
    actions.setPermission.mockResolvedValueOnce(ok([...HAS, "edit_pro_fee"]));
    await press(toggle("edit_pro_fee"));
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
  });

  it("with no answer, has the list read when nothing is open, never under a step, and later with no network", async () => {
    const lost = async () => {
      await press(manage());
      actions.setPermission.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      await press(toggle("approve_pros"));
      expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
    };
    await read(PERSON);
    await lost();
    // The next step may be a password, which would go with the page.
    await press(buttonIn(opened()!, "setPassword.action"));
    expect(refresh).not.toHaveBeenCalled();
    await press(buttonIn(host, "cancel"));
    expect(refresh).toHaveBeenCalledTimes(1);

    await lost();
    const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await press(manage());
    expect(refresh).toHaveBeenCalledTimes(1);
    online.mockReturnValue(true);
    await press(manage());
    await press(manage());
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it.each([
    ["was made", [...PERSON.permissions, "support_chat"]],
    ["was not made", PERSON.permissions],
  ] as [string, Permission[]][])(
    "still says so when the row is opened again with no network, until a list from after it: it %s",
    async (_, now) => {
      await read(PERSON);
      await press(manage());
      actions.setPermission.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      await press(toggle("support_chat"));
      const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
      // Told once: by the switch while it is there, or else beside the number, which may be wrong.
      const beside = () => host.querySelector('[data-part="doubt"]')?.textContent;
      expect(beside()).toBeUndefined();
      await press(manage());
      expect(beside()).toBe("errors.unconfirmed.status");
      await press(manage());
      expect(beside()).toBeUndefined();
      // It may be on for the API by now, and nothing has been read since.
      expect(on()).toEqual(["manage_requests", "approve_pros"]);
      expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
      expect(toggle("support_chat").closest("li")!.querySelector('[role="alert"]')).not.toBeNull();

      online.mockReturnValue(true);
      await press(buttonIn(opened()!, "setPassword.action"));
      expect(beside()).toBe("errors.unconfirmed.status");
      await press(buttonIn(host, "cancel"));
      expect(refresh).toHaveBeenCalledTimes(1);
      await read({ ...PERSON, permissions: now });
      expect(beside()).toBeUndefined();
      await press(manage());
      expect(alerts(host)).toEqual([]);
      expect(on()).toEqual(PERMISSIONS.filter((one) => now.includes(one)));
    },
  );

  const turned = ["support_chat", "approve_pros"] as const;
  it.each(
    turned.flatMap((one) =>
      (["before the list is read again", "with an older list", "after another step"] as const).map(
        (how) => [one, how] as const,
      ),
    ),
  )("still says so of %s when the row is opened again %s", async (one, how) => {
    const earlier = now();
    await read(PERSON);
    await press(manage());
    actions.setPermission.mockResolvedValueOnce(refusedWith("unconfirmed"));
    await press(toggle(one));
    if (how === "after another step") {
      await press(buttonIn(opened()!, "deactivate.action"));
      await press(buttonIn(host, "cancel"));
    } else await press(manage());
    expect(opened()).toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);
    if (how === "with an older list") await draw(earlier, PERSON);
    await press(manage());
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
    expect(toggle(one).closest("li")!.querySelector('[role="alert"]')).not.toBeNull();
    // Nothing is sent again by itself.
    expect(actions.setPermission).toHaveBeenCalledTimes(1);
  });

  describe("whatever the order of its answers and its lists", () => {
    const LOST = new TypeError("Failed to fetch");
    /** What a press comes to: whether the API made the change, and what the page is told. */
    const ENDS = {
      made: { made: true, told: "done" },
      "made, its answer lost": { made: true, told: "lost" },
      "made, the API too slow": { made: true, told: "slow" },
      "never made, no answer": { made: false, told: "lost" },
    } as const;
    type End = keyof typeof ENDS;
    /** `first` and `second` are their lists, `again` the one that the closed row asks for. */
    type Step = "first" | "answer" | "second" | "close" | "open" | "again";
    const after: Record<Step, readonly Step[]> = {
      first: [],
      answer: [],
      second: ["answer", "first"],
      close: ["answer"],
      open: ["close"],
      again: ["close", "first", "second"],
    };
    /** Every order in which each step comes after those it needs. */
    const orders = (left: readonly Step[]): Step[][] =>
      left.length === 0
        ? [[]]
        : left
            .filter((step) => !after[step].some((needed) => left.includes(needed)))
            .flatMap((step) =>
              orders(left.filter((other) => other !== step)).map((rest) => [step, ...rest]),
            );
    /** Anything that is not as the API has it is said to be in doubt. */
    const honest = (api: readonly Permission[], step: string) => {
      if (opened()) {
        const wrong = switches().flatMap((one, nth) =>
          (one.getAttribute("aria-checked") === "true") !== api.includes(PERMISSIONS[nth]!) &&
          !one.closest("li")!.querySelector('[role="alert"]')
            ? [PERMISSIONS[nth]]
            : [],
        );
        expect(wrong, step).toEqual([]);
      } else if (granted() !== `permissions.some ${api.length} 7`) {
        expect(host.querySelector('[data-part="doubt"]'), step).not.toBeNull();
      }
    };

    const firsts: End[] = ["made", "made, its answer lost", "never made, no answer"];
    const pairs = firsts.flatMap((first) =>
      (Object.keys(ENDS) as End[])
        .filter((second) => first !== "made" || second !== "made")
        .map((second) => [first, second] as const),
    );
    it.each(pairs)("the first one is %s and the second is %s", async (first, second) => {
      const lists = [first === "made" && "first", second === "made" && "second"] as const;
      const steps: Step[] = ["answer", "close", "open", "again"];
      for (const list of lists) if (list) steps.push(list);
      // One to be given and one to be taken away beside the first one's, and the same one again.
      for (const one of ["support_chat", "approve_pros", "edit_pro_fee"] as const) {
        for (const order of orders(steps)) {
          let api: readonly Permission[] = PERMISSIONS.filter((p) =>
            PERSON.permissions.includes(p),
          );
          const asked = () => [now(), api] as const;
          /** Sends a change, and gives how to end it. */
          const send = async (changed: Permission, end: End) => {
            let settle: [(answer: ReturnType<typeof refusedWith>) => void, (why: Error) => void];
            actions.setPermission.mockImplementationOnce(
              () => new Promise((resolve, reject) => (settle = [resolve, reject])),
            );
            await press(toggle(changed));
            return () => {
              const { made, told } = ENDS[end];
              if (made) api = PERMISSIONS.filter((p) => (p === changed) !== api.includes(p));
              return act(async () => {
                if (told === "lost") settle[1](LOST);
                else
                  settle[0]((told === "done" ? ok([...api]) : refusedWith("unconfirmed")) as never);
              });
            };
          };
          await read(PERSON);
          await press(manage());
          const endFirst = await send("edit_pro_fee", first);
          let endSecond = one === "edit_pro_fee" ? null : await send(one, second);
          await endFirst();
          const drawn: Partial<Record<Step, readonly [number, readonly Permission[]]>> = {
            first: asked(),
          };
          endSecond ??= await send(one, second);
          for (const step of order) {
            if (step === "answer") {
              await endSecond();
              drawn.second = asked();
            } else if (step === "close" || step === "open") {
              await press(manage());
              if (step === "close") drawn.again = asked();
            } else {
              const [at, permissions] = drawn[step]!;
              await draw(at, { ...PERSON, permissions: [...permissions] });
            }
            if (order.indexOf(step) >= order.indexOf("answer")) {
              honest(api, `${one}: ${order.join(", ")}: at ${step}`);
            }
          }
          expect(alerts(host), order.join(", ")).toEqual([]);
          expect(on()).toEqual(api);
          keepDoubts(PERSON.id, () => []);
          await act(async () => root.render(null));
        }
      }
    });
  });

  it("is told on the row that Back brings again with the list it had, and the list is read", async () => {
    const before = now();
    const list = () => draw(before, PERSON);
    const leave = () => act(async () => root.render(null));
    await list();
    await press(manage());
    actions.setPermission.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(toggle("support_chat"));
    const answer = held(actions.setPermission);
    await press(toggle("approve_pros"));
    await leave();
    refresh.mockClear();
    await list();
    expect(host.querySelector('[data-part="doubt"]')).not.toBeNull();
    await press(manage());
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
    // One that was sent before they left, and ends now, is in doubt all the same.
    await answer(refusedWith("unconfirmed"));
    expect(alerts(host)).toEqual(["errors.unconfirmed.status", "errors.unconfirmed.status"]);
    await press(manage());
    expect(refresh).toHaveBeenCalledTimes(1);

    await read(PERSON);
    expect(host.querySelector('[data-part="doubt"]')).toBeNull();
    await press(manage());
    expect(alerts(host)).toEqual([]);
    // An even older list of theirs, by Back again, does not know either.
    await leave();
    await list();
    expect(host.querySelector('[data-part="doubt"]')).not.toBeNull();
  });

  it.each([
    ["set back", -60_000],
    ["standing still", 0],
    ["going on", 60_000],
  ])(
    "is told until a list that was asked for since, on a page a link has opened: the clock %s",
    async (_, moved) => {
      // Higher than any mark before it: each of these is a day later than the last.
      const start = 1_900_000_000_000 + (moved + 60_000) * 1440;
      document.cookie = `${MARK_COOKIE}=${start}; Path=/admin/agents`;
      const before = now();
      expect(markAt(before)).toBe(start);
      // In Chromium the page still sees the cookies of the one that was loaded.
      jsdom.reconfigure({ url: "http://localhost/admin/queue" });
      expect(document.cookie).toBe("");
      vi.useFakeTimers({ toFake: ["Date"], now: start + moved });
      await draw(before, PERSON);
      await press(manage());
      actions.setPermission.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      await press(toggle("support_chat"));
      await press(manage());
      expect(host.querySelector('[data-part="doubt"]')).not.toBeNull();
      await draw(before, PERSON);
      expect(host.querySelector('[data-part="doubt"]')).not.toBeNull();
      vi.useRealTimers();
      jsdom.reconfigure({ url: "http://localhost/admin/agents" });
      await read(PERSON);
      expect(host.querySelector('[data-part="doubt"]')).toBeNull();
    },
  );

  it("is told, and the list is read, when another one's answer closes the row over it", async () => {
    await read(PERSON);
    await press(manage());
    // Pressed before the first one was lost.
    const other = held(actions.setPermission);
    await press(toggle("approve_pros"));
    actions.setPermission.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(toggle("support_chat"));
    await other(refusedWith("not_found"));
    expect(opened()).toBeNull();
    expect(host.querySelector('[data-part="doubt"]')).not.toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("stays under its switch while the row is open, and is over in a row that is new", async () => {
    await read(PERSON);
    await press(manage());
    actions.setPermission.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(toggle("support_chat"));
    // This list knows that it was not made. It does not take away what is being read.
    await read(PERSON);
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);

    await act(async () => root.render(null));
    await read(PERSON);
    expect(host.querySelector('[data-part="doubt"]')).toBeNull();
    await press(manage());
    expect(alerts(host)).toEqual([]);
  });

  it("is each one's own: the row under it has nothing to say", async () => {
    await read(PERSON, OTHER);
    await press(manage());
    actions.setPermission.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(toggle("support_chat"));
    await press(manage());
    const [first, second] = host.querySelectorAll("li");
    expect(first!.querySelector('[data-part="doubt"]')).not.toBeNull();
    expect(second!.querySelector('[data-part="doubt"]')).toBeNull();
  });

  it("is settled by its next try only if that goes through, and by no other one's", async () => {
    await read(PERSON);
    await press(manage());
    const lost = async (one: Permission) => {
      actions.setPermission.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      await press(toggle(one));
    };
    await lost("support_chat");
    await lost("edit_pro_fee");
    expect(alerts(host)).toHaveLength(2);
    actions.setPermission.mockResolvedValueOnce(refusedWith("forbidden"));
    await press(toggle("support_chat"));
    expect(alerts(host)).toEqual(["errors.unconfirmed.status", "errors.forbidden"]);
    await press(manage());
    await press(manage());
    // The refusal was about that try alone: the one before it may still have gone through.
    expect(alerts(host)).toEqual(["errors.unconfirmed.status", "errors.unconfirmed.status"]);
    actions.setPermission.mockResolvedValueOnce(refusedWith("unavailable"));
    await press(toggle("support_chat"));
    expect(alerts(host)).toEqual(["errors.unconfirmed.status", "errors.unconfirmed.status"]);
    // While it is tried again there is nothing to say of it yet.
    const answer = held(actions.setPermission);
    await press(toggle("support_chat"));
    expect(toggle("support_chat").closest("li")!.querySelector('[role="alert"]')).toBeNull();
    await answer(refusedWith("unavailable"));
    expect(alerts(host)).toHaveLength(2);
    // Its own answer settles it, also when another admin has turned it off since; not the other one.
    actions.setPermission.mockResolvedValueOnce(ok([...PERSON.permissions]));
    await press(toggle("support_chat"));
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
    expect(toggle("edit_pro_fee").closest("li")!.querySelector('[role="alert"]')).not.toBeNull();
  });

  it("says the last thing that is known: no answer after a refusal, and a refusal after others", async () => {
    await read(PERSON);
    await press(manage());
    actions.setPermission.mockResolvedValueOnce(refusedWith("forbidden"));
    await press(toggle("support_chat"));
    // Another one's change says nothing of this one.
    actions.setPermission.mockResolvedValueOnce(ok([...PERSON.permissions, "edit_pro_fee"]));
    await press(toggle("edit_pro_fee"));
    expect(alerts(host)).toEqual(["errors.forbidden"]);
    actions.setPermission.mockResolvedValueOnce(refusedWith("unconfirmed"));
    await press(toggle("support_chat"));
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
  });

  it.each([
    ["it went through", () => ok<Permission[]>(["manage_requests"]), []],
    ["they are no agent", () => refusedWith("not_found"), ["errors.not_found"]],
    ["it got no answer", () => refusedWith("unconfirmed"), []],
  ] as const)(
    "someone who becomes an admin while one is out has no switch from then on: %s",
    async (_, answered, told) => {
      await read(PERSON);
      await press(manage());
      const answer = held(actions.setPermission);
      await press(toggle("approve_pros"));
      await read({ ...PERSON, role: "admin", permissions: PERMISSIONS, manageable: false });
      expect(switches()).toEqual([]);
      expect(opened()).toBeNull();
      await answer(answered());
      expect(switches()).toEqual([]);
      expect(granted()).toBe("permissions.all");
      expect(alerts(host)).toEqual(told);
      expect(host.querySelector('[data-part="doubt"]')).toBeNull();

      // An agent again: nothing is left waiting.
      await read(PERSON);
      if (!opened()) await press(manage());
      expect(manage().hasAttribute("aria-disabled")).toBe(false);
      expect(switches().some((one) => one.hasAttribute("aria-disabled"))).toBe(false);
    },
  );

  it("someone who is no longer an agent: the row closes and says so", async () => {
    await read(PERSON);
    await press(manage());
    actions.setPermission.mockResolvedValueOnce(refusedWith("not_found"));
    await press(toggle("approve_pros"));
    expect(opened()).toBeNull();
    expect(alerts(host)).toEqual(["errors.not_found"]);
  });

  it("is what the last answer says, until a list that was read after it", async () => {
    const asked = now();
    await read(PERSON);
    await press(manage());
    actions.setPermission.mockResolvedValueOnce(ok(["manage_requests"]));
    await press(toggle("approve_pros"));
    await draw(asked, PERSON); // read before the change, drawn after it
    expect(on()).toEqual(["manage_requests"]);
    await read({ ...PERSON, permissions: PERMISSIONS });
    expect(on()).toEqual(PERMISSIONS);
  });
});

describe("a new temporary password", () => {
  it("says whose it is, the address its reset codes go to, and that a password manager is not to keep it as the viewer's", async () => {
    await read(PERSON);
    await open("setPassword");
    expect(opened()!.textContent).toContain(`columns.email: ${PERSON.email}mailbox`);
    expect(host.querySelector('[name="reason"]')).toBeNull(); // the API takes none here
    const account = find<HTMLInputElement>(host, 'input[autocomplete="username"]');
    expect([account.value, account.hidden, account.name]).toEqual([PERSON.email, true, ""]);
    // Shown, the password is a text field: without this Edge writes it to its profile, in clear.
    expect(find(host, "form").getAttribute("autocomplete")).toBe("off");
    expect(password().autocomplete).toBe("new-password");
    expect(find<HTMLFormElement>(host, "form").getAttribute("method")).toBe("post");
  });

  it("signs nobody in once someone else has turned the account off, and says so (#885)", async () => {
    await read(PERSON);
    await open("setPassword");
    const off = `setPassword.off ${NAME}`;
    await read({ ...PERSON, active: false }); // another row's answer brings the list
    expect(described(heading())).toEqual([off]);
    await type(password(), TYPED);
    actions.setPassword.mockResolvedValueOnce(ok(true));
    await press(submit());
    // The API set it all the same. It is not one to share: the reactivation takes another.
    expect(described(heading())).toEqual([`handover.once${off}`]);
    expect(find(host, "code").textContent).toBe(TYPED);
    // On again since that list: before this one was set, which is good then, or after, with
    // another. Nobody can say here.
    await read(SET);
    expect(described(heading())).toEqual([`handover.oncesetPassword.maybeOver ${NAME}`]);
  });

  it.each(SETS)("%s: asks for one before anything is sent", async (step, person) => {
    await read(person);
    await open(step);
    await press(submit());
    expect(actions[step]).not.toHaveBeenCalled();
    expect(alerts(host)).toEqual(["errors.temporary_password"]);
    expect(described(password())).toEqual(["errors.temporary_password"]);
    expect(password().getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(password());
  });

  it("asks again when it is still missing, or that press would not be heard", async () => {
    await read(PERSON);
    await open("setPassword");
    await press(submit());
    const first = find(host, '[role="alert"]');
    await press(submit());
    expect(alerts(host)).toEqual(["errors.temporary_password"]);
    expect(find(host, '[role="alert"]')).not.toBe(first);
    // Generate is an answer to it.
    await press(buttonIn(host, "password.generate"));
    expect(alerts(host)).toEqual([]);
  });

  it("is sent exactly as typed, once, for the row's own agent, and hidden while it leaves", async () => {
    await read(PERSON);
    await open("setPassword");
    await type(password(), TYPED);
    await press(buttonIn(host, "password.show"));
    expect(password().type).toBe("text");
    const answer = held(actions.setPassword);
    await press(submit());
    await press(submit());

    expect(password().type).toBe("password");
    expect(password().readOnly).toBe(true);
    expect(actions.setPassword).toHaveBeenCalledTimes(1);
    const [agentId, form] = actions.setPassword.mock.calls[0]!;
    expect(agentId).toBe(PERSON.id);
    expect([...form]).toEqual([["temporary_password", TYPED]]);
    // A password manager can write in a locked field too: what was sent is what is handed over.
    password().value = "another one";
    await answer(ok(true));
    expect(find(host, "code").textContent).toBe(TYPED);
  });

  it.each(SETS)("%s: is then on screen once, and only Done takes it away", async (step, person) => {
    await given(person, step);
    expect(document.activeElement).toBe(heading());
    expect(heading().textContent).toBe(`${step}.done ${NAME}`);
    // Read out with what to do, never with the password.
    expect(described(heading())).toEqual(["handover.oncesetPassword.share"]);
    expect([...host.querySelectorAll("dd")].map((value) => value.textContent)).toEqual([
      PERSON.email,
      TYPED,
    ]);
    expect(host.querySelector("form")).toBeNull();
    // Never sent to a translator with the page's words, and two spaces in it read as two.
    expect(find(host, "code").getAttribute("translate")).toBe("no");
    expect(find(host, "code").classList).toContain("whitespace-pre-wrap");

    // Nothing else is offered, and the key that closes the steps does not close this one.
    expect(manageable()).toBe(false);
    await escape(heading());
    expect(host.querySelector("code")?.textContent).toBe(TYPED);
    // The page is not asked for again while the password is on it: see `actions.ts`.
    expect(refresh).not.toHaveBeenCalled();

    await press(buttonIn(host, "handover.done"));
    expect(opened()).toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(manage());
  });

  it("has the list read again too when they leave by a link instead of Done", async () => {
    await given();
    expect(refresh).not.toHaveBeenCalled();
    await act(async () => root.render("another page"));
    // Or the way back would show the list as it was before.
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("does not ask for the list with no network: the browser would put its own page here", async () => {
    await given();
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await press(buttonIn(host, "handover.done"));
    expect(refresh).not.toHaveBeenCalled();
    expect(badges()).toEqual([["passwords.temporary", "info-soft"]]);
  });

  it("stays on screen when the list is read again around it", async () => {
    await given({ ...PERSON, password: "temporary_expired" });
    await read({ ...PERSON, password: "temporary" });
    expect(host.querySelector("code")?.textContent).toBe(TYPED);
  });

  it("is what the row says of the account until a list that was read after it", async () => {
    const before = now();
    await given({ ...PERSON, password: "temporary_expired" });
    expect(badges()).toEqual([["passwords.temporary", "info-soft"]]);
    // Another row's answer can bring a list that was read before this password was set.
    await draw(before, { ...PERSON, password: "temporary_expired" });
    expect(badges()).toEqual([["passwords.temporary", "info-soft"]]);
    await press(buttonIn(host, "handover.done"));
    expect(badges()).toEqual([["passwords.temporary", "info-soft"]]);
    // They chose their own meanwhile: the newest list has the last word.
    await read({ ...PERSON, password: "own" });
    expect(badges()).toEqual([]);
  });

  describe.each(["copies", "refuses"] as const)("a clipboard that %s it late (#889)", (end) => {
    async function copied(meanwhile: () => Promise<void>) {
      await read(PERSON);
      await open("setPassword");
      await type(password(), TYPED);
      const slow = slowClipboard();
      await press(buttonIn(host, "password.copy"));
      expect(slow.writeText.mock.calls).toEqual([[TYPED]]);
      await meanwhile();
      submit().focus();
      await slow[end]();
      expect(document.activeElement).toBe(submit());
      expect(password().type).toBe("password");
      const lines = [...opened()!.querySelectorAll('[role="status"]')];
      return lines.map((line) => line.textContent);
    }

    it("says nothing of the password that was typed since", async () => {
      expect(await copied(() => type(password(), "another one"))).toEqual(["", "", ""]);
    });

    it("says how it went to someone who only went on to the button", async () => {
      const line = end === "copies" ? "password.copied" : "password.copyFailed";
      expect(await copied(async () => undefined)).toEqual(["", line, ""]);
    });
  });

  it("is copied exactly, and what is said of it never repeats it", async () => {
    const writeText = clipboard();
    await given();
    await press(buttonIn(host, "handover.copy"));
    expect(writeText.mock.calls).toEqual([[TYPED]]);
    // The heading has the focus and is read out: it is not said a second time.
    const lines = () =>
      [...opened()!.querySelectorAll('[role="status"]')].map((line) => line.textContent);
    expect(lines()).toEqual(["", "password.copied"]);

    writeText.mockRejectedValue(new DOMException("no", "NotAllowedError"));
    for (const pressed of [press, pressInSafari]) {
      getSelection()?.removeAllRanges();
      await pressed(buttonIn(host, "handover.copy"));
      expect(lines()).toEqual(["", "password.copyFailed"]);
      expect(getSelection()?.toString()).toBe(TYPED);
    }
  });

  it.each<[AgentError, number | null, string, boolean]>([
    ["too_short", 14, "errors.too_short 14", true],
    ["too_long", 128, "errors.too_long 128", true],
    ["same_password", null, "errors.same_password", true],
    ["not_accepted", null, "errors.not_accepted", false],
    ["forbidden", null, "errors.forbidden", false],
    ["unavailable", null, "errors.unavailable", false],
    ["unconfirmed", null, "errors.unconfirmed.password", false],
  ])(
    "%s: says so where it is, and keeps what was typed",
    async (error, amount, sentence, field) => {
      await read(PERSON);
      await open("setPassword");
      await type(password(), TYPED);
      actions.setPassword.mockResolvedValueOnce(refusedWith(error, amount));
      await press(submit());

      expect(alerts(host)).toEqual([sentence]);
      expect(described(password())).toEqual(field ? [sentence] : []);
      expect(document.activeElement === password()).toBe(field);
      expect(password().value).toBe(TYPED);
      expect(password().type).toBe("password");
      expect(refresh).not.toHaveBeenCalled();
      // And it can be sent again, as it is.
      const sent: string[] = [];
      actions.setPassword.mockImplementationOnce(async (_, form) => {
        sent.push(String(form.get("temporary_password")));
        return ok(true);
      });
      await press(submit());
      expect(sent).toEqual([TYPED]);
    },
  );

  it("what is wrong with it finds someone who waits on the row's own button", async () => {
    await read(PERSON);
    await open("setPassword");
    await type(password(), TYPED);
    const answer = held(actions.setPassword);
    await press(submit());
    manage().focus(); // in the row, and not in the form
    await answer(refusedWith("too_short", 14));
    expect(document.activeElement).toBe(password());
  });

  it("someone who is no longer an agent: the step is over, and the row says why", async () => {
    await read(PERSON);
    await open("setPassword");
    await type(password(), TYPED);
    actions.setPassword.mockResolvedValueOnce(refusedWith("not_found"));
    await press(submit());
    expect(opened()).toBeNull();
    expect(alerts(host)).toEqual(["errors.not_found"]);
    expect(document.activeElement).toBe(find(host, '[role="alert"]'));
    // The next press is about something else.
    await press(manage());
    expect(alerts(host)).toEqual([]);
  });
});

describe("each step", () => {
  it.each(["setPassword", "deactivate", "reactivate"] as const)(
    "%s: says that it is being sent, and no longer what the last try came to",
    async (step) => {
      await read(step === "reactivate" ? OFF : PERSON);
      await open(step);
      if (step !== "deactivate") await type(password(), TYPED);
      actions[step].mockResolvedValueOnce(refusedWith("not_accepted"));
      await press(submit());
      expect(alerts(host)).toEqual(["errors.not_accepted"]);
      const fields = {
        setPassword: ["temporary_password"],
        deactivate: ["reason"],
        reactivate: ["temporary_password", "reason"],
      };
      expect(changeable(find(opened()!, "form"))).toEqual(fields[step]);
      const answer = held(actions[step]);
      await press(submit());
      // What shows is what was sent.
      expect(changeable(find(opened()!, "form"))).toEqual([]);
      expect(alerts(host)).toEqual([]);
      const status = opened()!.querySelectorAll('[role="status"]');
      expect([...status].at(-1)?.textContent).toBe("saving");
      await answer(ok(true));
    },
  );
});

describe("two rows at once", () => {
  let first: Element;
  let second: Element;
  beforeEach(async () => {
    await read(PERSON, OTHER);
    const [above, below] = host.querySelectorAll("li");
    [first, second] = [above!, below!];
  });
  /** The first row's step, on its way and not answered yet. */
  async function away(step: "setPassword" | "deactivate") {
    await open(step, first);
    if (step === "setPassword") await type(find(first, "[name]"), TYPED);
    const answer = held(actions[step]);
    await press(find(first, '[type="submit"]'));
    return answer;
  }

  it.each([
    ["the new password", "setPassword", () => ok<true>(true), "setPassword.done"],
    [
      "what is wrong with it",
      "setPassword",
      () => refusedWith("too_short", 9),
      "errors.too_short 9",
    ],
    ["that the step is over", "deactivate", () => ok<true>(true), "deactivate.done"],
  ] as const)(
    "%s: the answer leaves someone who is typing in the other one there",
    async (_, step, comes, sentence) => {
      const answer = await away(step);
      await open("deactivate", second);
      const typing = find<HTMLTextAreaElement>(second, "textarea");
      typing.focus();
      await answer(comes());
      expect(first.textContent).toContain(sentence);
      expect(document.activeElement).toBe(typing);
      // Told where they are, by a line that is read out.
      const lines = [...first.querySelectorAll('[role="status"], [role="alert"]')];
      expect(lines.some((line) => line.textContent.startsWith(sentence))).toBe(true);
    },
  );

  it("a copy that the browser refuses late leaves them there too, with nothing selected", async () => {
    const answer = await away("setPassword");
    await answer(ok(true));
    const slow = slowClipboard();
    await press(buttonIn(first, "handover.copy"));
    await open("deactivate", second);
    const typing = find<HTMLTextAreaElement>(second, "textarea");
    typing.focus();
    await slow.refuses();
    expect(document.activeElement).toBe(typing);
    expect(getSelection()?.toString()).toBe("");
    const lines = [...find(first, '[data-part="open"]').querySelectorAll('[role="status"]')];
    expect(lines.at(-1)?.textContent).toBe("password.copyFailed");
  });

  describe("with a password in each, the page has one clipboard (#889)", () => {
    const password = (row: ParentNode) =>
      find<HTMLInputElement>(row, '[name="temporary_password"]');
    const copy = (row: ParentNode) => buttonIn(row, "password.copy");
    const line = (row: ParentNode) =>
      [...find(row, "form").querySelectorAll('[role="status"]')].at(1)?.textContent;
    beforeEach(async () => {
      for (const [row, value] of [[first, "for Ana"] as const, [second, "for Beto"] as const]) {
        await open("setPassword", row);
        await type(password(row), value);
      }
    });

    it("only the newest copy says that it is in it", async () => {
      const slow = slowClipboard();
      await press(copy(first));
      await slow.copies(0);
      expect([line(first), line(second)]).toEqual(["password.copied", ""]);
      // From the press on: which password is in it is not known until the answer.
      await press(copy(second));
      expect([line(first), line(second)]).toEqual(["", ""]);
      await slow.copies(1);
      expect([line(first), line(second)]).toEqual(["", "password.copied"]);

      // An answer that is still out when the other one is copied says nothing either.
      await press(copy(first));
      await press(copy(second));
      await slow.copies(2);
      await slow.copies(3);
      expect([line(first), line(second)]).toEqual(["", "password.copied"]);

      // What is said of anything else stays.
      await press(buttonIn(first, "password.generate"));
      await press(copy(second));
      expect(line(first)).toBe("password.generated");
    });

    it("anything else that is done in one leaves the copy of the other alone", async () => {
      const slow = slowClipboard();
      await press(copy(first));
      await type(password(second), "another one");
      await slow.copies(0);
      expect(line(first)).toBe("password.copied");
      await press(buttonIn(second, "password.generate"));
      expect(line(first)).toBe("password.copied");

      // One that was closed and opened again counts as before.
      await press(buttonIn(second, "cancel"));
      await open("setPassword", second);
      expect(line(first)).toBe("password.copied");
      await type(password(second), "for Beto");
      await press(copy(second));
      expect(line(first)).toBe("");
    });

    it("an older copy that is refused shows and selects nothing, in Safari either", async () => {
      const slow = slowClipboard();
      await pressInSafari(copy(first));
      await pressInSafari(copy(second));
      await slow.refuses(0);
      expect([password(first).type, line(first)]).toEqual(["password", ""]);
      expect(document.activeElement).toBe(document.body);
    });
  });

  it("each one waits for its own answer only", async () => {
    const answer = await away("setPassword");
    await open("deactivate", second);
    const later = held(actions.deactivate);
    await press(find(second, '[type="submit"]'));
    await answer(refusedWith("too_short", 9));

    const again = find<HTMLButtonElement>(first, '[type="submit"]');
    expect(again.textContent).toBe("setPassword.submit");
    expect(again.hasAttribute("aria-disabled")).toBe(false);
    expect(find<HTMLInputElement>(first, "[name]").readOnly).toBe(false);
    expect(find(second, '[type="submit"]').textContent).toBe("saving");
    // It can be left as well, before the other one is answered.
    await press(buttonIn(first, "cancel"));
    expect(first.querySelector("form")).toBeNull();
    await later(ok(true));
  });
});

describe("a request that got no answer", () => {
  it("may have gone through, and the row says so until the API answers another", async () => {
    await read(PERSON);
    await open("setPassword");
    const answers = async (answer: () => Promise<Awaited<ReturnType<Action>>>) => {
      await type(password(), TYPED);
      actions.setPassword.mockImplementationOnce(answer);
      await press(submit());
      return alerts(host);
    };
    const lost = () => Promise.reject(new TypeError("Failed to fetch"));
    expect(await answers(lost)).toEqual(["errors.unconfirmed.password"]);
    // Nothing changed with this try; the one before it may have changed it.
    expect(await answers(async () => refusedWith("unavailable"))).toEqual([
      "errors.unconfirmed.password",
    ]);
    expect(await answers(async () => refusedWith("too_short", 9))).toEqual(["errors.too_short 9"]);
    expect(await answers(async () => refusedWith("unavailable"))).toEqual(["errors.unavailable"]);
    expect(caught).not.toHaveBeenCalled();
  });

  it("has the list read again when the step is left, whatever another try was told (#887)", async () => {
    await read(PERSON);
    await open("setPassword");
    await type(password(), TYPED);
    actions.setPassword.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(submit());
    actions.setPassword.mockResolvedValueOnce(refusedWith("too_short", 9));
    await press(submit());
    expect(refresh).not.toHaveBeenCalled();
    await press(buttonIn(host, "cancel"));
    expect(refresh).toHaveBeenCalledTimes(1);
    // Once: what is opened and closed after that is no reason to.
    await open("setPassword");
    await press(buttonIn(host, "cancel"));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("never has it read between two steps: what comes next may be a password (#887)", async () => {
    await read(OFF);
    await open("reactivate");
    await type(password(), TYPED);
    actions.reactivate.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(submit());
    actions.reactivate.mockResolvedValueOnce(refusedWith("already_active"));
    await press(submit());
    await press(buttonIn(opened()!, "setPassword.action"));
    await type(password(), TYPED);
    actions.setPassword.mockResolvedValueOnce(ok(true));
    await press(submit());
    expect(find(host, "code").textContent).toBe(TYPED);
    expect(refresh).not.toHaveBeenCalled();
    await press(buttonIn(host, "handover.done"));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("has it read as the next step is left when there was no network for this one (#887)", async () => {
    await read(PERSON);
    await open("deactivate");
    actions.deactivate.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(submit());
    const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await press(buttonIn(host, "cancel"));
    expect(refresh).not.toHaveBeenCalled();
    online.mockReturnValue(true);
    for (const before of [0, 1]) {
      await open("setPassword");
      expect(refresh).toHaveBeenCalledTimes(before);
      await press(buttonIn(host, "cancel"));
      expect(refresh).toHaveBeenCalledTimes(1);
    }
  });

  it("is settled by one that goes through: the list is read once, after the password is gone", async () => {
    await read(PERSON);
    await open("setPassword");
    await type(password(), TYPED);
    actions.setPassword.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(submit());
    actions.setPassword.mockResolvedValueOnce(ok(true));
    await press(submit());
    expect(refresh).not.toHaveBeenCalled();
    await press(buttonIn(host, "handover.done"));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("has the list read again when the step is left, which may be old, but never under it", async () => {
    await read(OFF);
    await open("reactivate");
    await type(password(), TYPED);
    actions.reactivate.mockRejectedValue(new TypeError("Failed to fetch"));
    await press(submit());
    await press(submit());
    expect(actions.reactivate).toHaveBeenCalledTimes(2);
    expect(refresh).not.toHaveBeenCalled();
    await press(buttonIn(host, "cancel"));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("stays in doubt whatever another step comes to", async () => {
    await read(PERSON);
    await open("deactivate");
    actions.deactivate.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(submit());
    await press(buttonIn(host, "cancel"));
    await open("setPassword");
    await type(password(), "short");
    actions.setPassword.mockResolvedValueOnce(refusedWith("too_short", 10));
    await press(submit());
    await press(buttonIn(host, "cancel"));
    await open("deactivate");
    actions.deactivate.mockResolvedValueOnce(refusedWith("unavailable"));
    await press(submit());
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
  });

  it("says nothing of another step", async () => {
    await read(PERSON);
    await open("deactivate");
    actions.deactivate.mockResolvedValueOnce(refusedWith("unconfirmed"));
    await press(submit());
    expect(alerts(host)).toEqual(["errors.unconfirmed.status"]);
    await press(buttonIn(host, "cancel"));

    await open("setPassword");
    await type(password(), TYPED);
    actions.setPassword.mockResolvedValueOnce(refusedWith("unavailable"));
    await press(submit());
    expect(alerts(host)).toEqual(["errors.unavailable"]);
  });

  it("a page older than the deploy that answers goes to the error screen", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    await read(PERSON);
    await open("deactivate");
    const unknown = new UnrecognizedActionError("Server Action was not found on the server.");
    actions.deactivate.mockRejectedValueOnce(unknown);
    await press(submit());
    expect(caught.mock.calls).toEqual([[unknown]]);
  });
});

describe("turning an account off", () => {
  it("sends the reason, then the row says it is off and the focus is back on its button", async () => {
    await read(PERSON);
    await open("deactivate");
    expect(find(host, `label[for="${reason().id}"]`).textContent).toBe("reason.label");
    expect(described(reason())).toEqual(["reason.hint 500"]);
    expect(reason().maxLength).toBe(500);
    await type(reason(), "Left the team.");
    actions.deactivate.mockResolvedValueOnce(ok(true));
    await press(submit());

    const [agentId, form] = actions.deactivate.mock.calls[0]!;
    expect(agentId).toBe(PERSON.id);
    expect([...form]).toEqual([["reason", "Left the team."]]);
    expect(opened()).toBeNull();
    expect(said()).toBe(`deactivate.done ${NAME}`);
    // Its own badge says it at once, before the list does and even if the list cannot be read.
    expect(badges()).toEqual([["status.off", "raised"]]);
    expect(document.activeElement).toBe(manage());
    expect(alerts(host)).toEqual([]);
    // The answer brought the list with it: it is not asked for a second time.
    expect(refresh).not.toHaveBeenCalled();
    // And what may be done next is to turn it on.
    await press(manage());
    expect(buttonIn(opened()!, "reactivate.action")).toBeTruthy();
    expect(said()).toBe("");
  });

  it("someone else was faster: the row says so, and what is true now", async () => {
    await read(PERSON);
    await open("deactivate");
    actions.deactivate.mockResolvedValueOnce(refusedWith("already_inactive"));
    await press(submit());
    expect(opened()).toBeNull();
    expect(alerts(host)).toEqual([`errors.already_inactive ${NAME}`]);
    expect(document.activeElement).toBe(find(host, '[role="alert"]'));
    expect(badges()).toEqual([["status.off", "raised"]]);
    // Until a list that was read since says something else.
    await read(PERSON);
    expect(badges()).toEqual([]);
  });

  it("someone who is no longer an agent: the step is over, and the row says why", async () => {
    await read(PERSON);
    await open("deactivate");
    actions.deactivate.mockResolvedValueOnce(refusedWith("not_found"));
    await press(submit());
    expect(opened()).toBeNull();
    expect(alerts(host)).toEqual(["errors.not_found"]);
  });

  it("anything else keeps the reason, and says it in the step", async () => {
    await read(PERSON);
    await open("deactivate");
    await type(reason(), "Left the team.");
    actions.deactivate.mockResolvedValueOnce(refusedWith("not_accepted"));
    await press(submit());
    expect(alerts(host)).toEqual(["errors.not_accepted"]);
    expect(reason().value).toBe("Left the team.");
    expect(badges()).toEqual([]);
  });
});

describe("turning an account on again (#885)", () => {
  it("sends the new password and the reason, once, for the row's own agent", async () => {
    await read(OFF);
    await open("reactivate");
    expect(find(host, "form").getAttribute("autocomplete")).toBe("off");
    expect(described(reason())).toEqual(["reason.hint 500"]);
    await type(password(), TYPED);
    await type(reason(), "Back in the team.");
    const answer = held(actions.reactivate);
    await press(submit());
    await press(submit());

    expect(actions.reactivate).toHaveBeenCalledTimes(1);
    const [agentId, form] = actions.reactivate.mock.calls[0]!;
    expect(agentId).toBe(PERSON.id);
    expect([...form]).toEqual([
      ["temporary_password", TYPED],
      ["reason", "Back in the team."],
    ]);
    // Said wherever in the row they wait for it.
    manage().focus();
    await answer(ok(true));
    expect(document.activeElement).toBe(heading());
  });

  it("is what the row says of the account until a list that was read after it", async () => {
    const NOW = [
      ["columns.role", "admin.roles.agent"],
      ["columns.status", "status.active"],
      ["columns.password", "passwords.temporary"],
    ];
    const before = now();
    await given(OFF, "reactivate");
    expect(facts()).toEqual(NOW);
    // Another row's answer can bring a list that was read before this account was on.
    await draw(before, OFF);
    expect(facts()).toEqual(NOW);
    expect(described(heading())).toEqual(["handover.oncesetPassword.share"]);
    expect(host.querySelector("code")?.textContent).toBe(TYPED);
    await press(buttonIn(host, "handover.done"));
    expect(facts()).toEqual(NOW);
    await draw(before, OFF);
    expect(facts()).toEqual(NOW);
    await press(manage());
    expect(offered()).toEqual(["setPassword.action", "deactivate.action"]);
    // Someone turned it off meanwhile: the newest list has the last word.
    await read(OFF);
    expect(badges()).toEqual([["status.off", "raised"]]);
  });

  it("keeps both fields when it is refused, and says which one is wrong", async () => {
    await read(OFF);
    await open("reactivate");
    await type(password(), TYPED);
    await type(reason(), "Back in the team.");
    for (const [refusal, sentence, onField] of [
      [refusedWith("same_password"), "errors.same_password", true],
      [refusedWith("too_short", 14), "errors.too_short 14", true],
      [refusedWith("unconfirmed"), "errors.unconfirmed.status", false],
    ] as const) {
      actions.reactivate.mockResolvedValueOnce(refusal);
      await press(submit());
      expect(alerts(host)).toEqual([sentence]);
      expect(described(password())).toEqual(onField ? [sentence] : []);
      expect([password().value, reason().value]).toEqual([TYPED, "Back in the team."]);
      expect(badges()).toEqual([["status.off", "raised"]]);
    }
  });

  describe("when the account was on already", () => {
    let before: number;
    beforeEach(async () => {
      before = now();
      await read(OFF);
      await open("reactivate");
      await type(password(), TYPED);
      actions.reactivate.mockResolvedValueOnce(refusedWith("already_active"));
      await press(submit());
    });

    it("says so and hands nothing over: which password it has is not known here", async () => {
      expect(document.activeElement).toBe(heading());
      expect(heading().textContent).toBe(`errors.already_active ${NAME}`);
      expect(described(heading())).toEqual(["reactivate.already"]);
      expect(facts()[1]).toEqual(["columns.status", "status.active"]);
      expect(host.querySelector("code")).toBeNull();
      expect(whereIs(TYPED, host)).toEqual([]);
    });

    it("offers a new one: one press, and the step is open on that account, empty", async () => {
      await press(buttonIn(opened()!, "setPassword.action"));
      expect(document.activeElement).toBe(heading());
      expect(heading().textContent).toBe(`setPassword.title ${NAME}`);
      expect(password().value).toBe("");
      await type(password(), TYPED);
      actions.setPassword.mockResolvedValueOnce(ok(true));
      await press(submit());
      expect(actions.setPassword.mock.calls[0]![0]).toBe(PERSON.id);
      expect(actions.reactivate).toHaveBeenCalledTimes(1);
      expect(host.querySelector("code")?.textContent).toBe(TYPED);
    });

    it("can be left for later", async () => {
      await press(buttonIn(host, "reactivate.later"));
      expect(opened()).toBeNull();
      expect(document.activeElement).toBe(manage());
      expect(badges()).toEqual([]);
    });

    it("offers it for as long as the account is on, and no longer", async () => {
      // A list that was read before says that it is off; one that was read since, that it is on.
      await draw(before, OFF);
      expect(offered()).toEqual(["setPassword.action", "reactivate.later"]);
      await read(SET);
      expect(offered()).toEqual(["setPassword.action", "reactivate.later"]);

      await read({ ...SET, active: false });
      expect(opened()).toBeNull();
      expect(facts()[1]).toEqual(["columns.status", "status.off"]);
      expect(said()).toBe(`deactivate.done ${NAME}`);
      expect(document.activeElement).toBe(manage());
      // It does not come back with the account, and nobody is told still that it is off.
      await read(SET);
      expect(opened()).toBeNull();
      expect(said()).toBe("");
      await read({ ...SET, active: false });
      await press(manage());
      expect(offered()).toEqual(["reactivate.action"]);
    });
  });
});

describe.each(SETS)("a password on screen that stops working: %s", (step, person) => {
  const LATER: readonly [string, Partial<Person>, string, string[]][] = [
    [
      "someone turned the account off",
      { active: false },
      `setPassword.off ${NAME}`,
      ["reactivate.action"],
    ],
    [
      "the agent has their own",
      { password: "own" },
      `setPassword.over ${NAME}`,
      ["setPassword.action", "deactivate.action"],
    ],
    [
      "the agent has their own, and someone turned the account off",
      { active: false, password: "own" },
      `setPassword.off ${NAME}`,
      ["reactivate.action"],
    ],
    [
      "it ran out",
      { password: "temporary_expired" },
      `setPassword.over ${NAME}`,
      ["setPassword.action", "deactivate.action"],
    ],
  ];

  describe.each(LATER)("%s", (_, change, sentence, offers) => {
    const LATEST = { ...SET, ...change };
    const latest = [
      ["columns.role", "admin.roles.agent"],
      ["columns.status", LATEST.active ? "status.active" : "status.off"],
      ["columns.password", `passwords.${LATEST.password}`],
    ];

    it.each([
      ["the first list since says it", []],
      ["a list said first that all was well", [SET]],
    ])("%s: it is no longer one to share, and the row knows", async (_, lists) => {
      await given(person, step);
      const lines = document.getElementById(heading().getAttribute("aria-describedby")!)!;
      for (const list of lists) await read(list);
      expect(heading().textContent).toBe(`${step}.done ${NAME}`);
      expect(described(heading())).toEqual(["handover.oncesetPassword.share"]);

      const copy = buttonIn(host, "handover.copy");
      copy.focus();
      await read(LATEST);
      expect(facts()).toEqual(latest);
      expect(heading().textContent).toBe(`setPassword.title ${NAME}`);
      expect(described(heading())).toEqual([`handover.once${sentence}`]);
      // Read out as it changes: a region that was there already.
      expect(document.getElementById(lines.id)).toBe(lines);
      expect(lines.getAttribute("aria-live")).toBe("polite");
      // It is still the one place where the password is, and only Done takes it away.
      expect(document.activeElement).toBe(copy);
      expect(manageable()).toBe(false);
      await escape(copy);
      expect(find(host, "code").textContent).toBe(TYPED);
      expect(refresh).not.toHaveBeenCalled();

      await press(buttonIn(host, "handover.done"));
      expect(facts()).toEqual(latest);
      expect(whereIs(TYPED, host)).toEqual([]);
      await press(manage());
      expect(offered()).toEqual(offers);
    });
  });

  it.each<[string, Partial<Person>]>([
    ["was turned off, and on again", { active: false }],
    ["had their own", { password: "own" }],
    ["let it run out", { password: "temporary_expired" }],
  ])("the agent %s, and has a temporary one: it is not one to share again", async (_, between) => {
    await given(person, step);
    await read({ ...SET, ...between });
    // By the list alone it could be the one on screen.
    for (let again = 0; again < 2; again += 1) {
      await read(SET);
      expect(facts()).toContainEqual(["columns.password", "passwords.temporary"]);
      expect(heading().textContent).toBe(`setPassword.title ${NAME}`);
      expect(described(heading())).toEqual([`handover.oncesetPassword.maybeOver ${NAME}`]);
      expect(find(host, "code").textContent).toBe(TYPED);
    }
    // Off again: that is what there is to say now.
    await read({ ...SET, active: false });
    expect(described(heading())).toEqual([`handover.oncesetPassword.off ${NAME}`]);

    // The next password is a new one, and good.
    await press(buttonIn(host, "handover.done"));
    await given({ ...SET, active: step === "setPassword" }, step);
    expect(heading().textContent).toBe(`${step}.done ${NAME}`);
    expect(described(heading())).toEqual(["handover.oncesetPassword.share"]);
  });

  it.each<[string, Partial<Person>]>([
    ["had their own", { password: "own" }],
    ["had let one run out", { password: "temporary_expired" }],
  ])("a list read before it, when the agent %s, says nothing of it", async (_, then) => {
    const before = now();
    await given(person, step);
    await draw(before, { ...person, ...then });
    expect(heading().textContent).toBe(`${step}.done ${NAME}`);
    expect(described(heading())).toEqual(["handover.oncesetPassword.share"]);
    await read(SET);
    expect(described(heading())).toEqual(["handover.oncesetPassword.share"]);
  });

  it.each([
    ["while it is on screen", false],
    ["while it is on its way", true],
  ])("the agent is made an admin %s: it is shown until Done, and no longer", async (_, early) => {
    const ADMIN: Person = { ...SET, role: "admin", manageable: false };
    await read(person);
    await open(step);
    await type(password(), TYPED);
    const answer = held(actions[step]);
    await press(submit());
    if (early) await read(ADMIN);
    await answer(ok(true));
    await read(ADMIN);
    expect(find(host, "code").textContent).toBe(TYPED);
    expect(described(heading())).toEqual(["handover.oncesetPassword.share"]);
    await press(buttonIn(host, "handover.done"));
    expect(opened()).toBeNull();
    expect(manageable()).toBe(false);
    expect(whereIs(TYPED, host)).toEqual([]);
  });

  it("nothing of what was true before is left for someone who was elsewhere", async () => {
    await read(person, OTHER);
    const [first, second] = host.querySelectorAll("li");
    await open(step, first);
    await type(find(first!, '[name="temporary_password"]'), TYPED);
    const answer = held(actions[step]);
    await press(find(first!, '[type="submit"]'));
    await press(buttonIn(second!, "manage"));
    await answer(ok(true));
    const told = () =>
      [...first!.querySelectorAll('[role="status"]')].map((line) => line.textContent).join("");
    expect(told()).toBe(`${step}.done ${NAME}`);

    // The sentence is read out, and the title that it changed is not: nobody has set a new one.
    await read({ ...SET, active: false }, OTHER);
    expect(told()).toBe("");
    expect(find(first!, "h2").textContent).toBe(`setPassword.title ${NAME}`);
    expect(first!.textContent).not.toContain(`${step}.done`);
    expect(first!.textContent).not.toContain("setPassword.share");
    expect(document.activeElement).toBe(buttonIn(second!, "manage"));
  });
});

describe("what a row was told, and the lists (#885)", () => {
  it("each answer gives way to the lists that were read after it, and to no other", async () => {
    await given(OFF, "reactivate");
    await press(buttonIn(host, "handover.done"));
    const between = now(); // the agent has their own password by then, and the account is on
    await open("deactivate");
    actions.deactivate.mockResolvedValueOnce(ok(true));
    await press(submit());
    expect(facts().slice(1)).toEqual([
      ["columns.status", "status.off"],
      ["columns.password", "passwords.temporary"],
    ]);
    await draw(between, PERSON);
    expect(facts().slice(1)).toEqual([
      ["columns.status", "status.off"],
      ["columns.password", "passwords.own"],
    ]);
    // Said for as long as it is so: someone else has turned the account on again.
    expect(said()).toBe(`deactivate.done ${NAME}`);
    await read(SET);
    expect(facts()[1]).toEqual(["columns.status", "status.active"]);
    expect(said()).toBe("");
  });

  it.each(["actions", "setPassword", "deactivate"] as const)(
    "someone who is an admin by now is offered nothing more (%s)",
    async (step) => {
      await read(PERSON);
      await (step === "actions" ? press(manage()) : open(step));
      await read({ ...PERSON, role: "admin", manageable: false });
      expect(opened()).toBeNull();
      expect(host.querySelectorAll("button")).toHaveLength(0);
    },
  );

  it("a list of the same millisecond has the last word: it was asked for with the answer there", async () => {
    await read(PERSON);
    await open("deactivate");
    const answer = ok<true>(true);
    actions.deactivate.mockResolvedValueOnce(answer);
    await press(submit());
    await draw(answer.at, PERSON); // on again already
    expect(facts()[1]).toEqual(["columns.status", "status.active"]);
  });

  it("a list that knows more than an answer that comes late has the last word", async () => {
    await read(OFF);
    await open("reactivate");
    await type(password(), TYPED);
    const release = held(actions.reactivate);
    await press(submit());
    const late = ok<true>(true);
    await read({ ...SET, active: false }); // on by then, and off again
    await release(late);
    expect(find(host, "code").textContent).toBe(TYPED);
    expect(facts()[1]).toEqual(["columns.status", "status.off"]);
    expect(described(heading())).toEqual([`handover.oncesetPassword.off ${NAME}`]);
  });
});

describe.each(SETS)("where the password is: %s", (step, person) => {
  it("only in its field, then only in the one place to read it, and nowhere once Done is pressed", async () => {
    const printed = (["log", "info", "warn", "error", "debug"] as const).map((method) =>
      vi.spyOn(console, method).mockImplementation(() => undefined),
    );
    await read(person);
    await open(step);
    await type(password(), TYPED);
    expect(whereIs(TYPED, host)).toEqual(["fields"]);
    await press(buttonIn(host, "password.show"));
    expect(whereIs(TYPED, host)).toEqual(["fields"]);
    actions[step].mockResolvedValueOnce(ok(true));
    await press(submit());
    // On screen now, so React has it too: this look does find what is there.
    expect(whereIs(TYPED, host)).toEqual(["markup", "react"]);

    await press(buttonIn(host, "handover.done"));
    expect(whereIs(TYPED, host)).toEqual([]);
    for (const print of printed) expect(print).not.toHaveBeenCalled();
  });

  it("nowhere once the step is left, sent or not", async () => {
    await read(person);
    await open(step);
    await type(password(), TYPED);
    await press(buttonIn(host, "cancel"));
    expect(whereIs(TYPED, host)).toEqual([]);

    await open(step);
    await type(password(), TYPED);
    actions[step].mockResolvedValueOnce(refusedWith("too_short", 9));
    await press(submit());
    // React keeps what a form was sent with while that form is there (`useFormStatus`).
    expect(whereIs(TYPED, host)).toEqual(["fields", "react"]);
    await press(buttonIn(host, "cancel"));
    expect(whereIs(TYPED, host)).toEqual([]);
  });

  it.each<[string, () => Promise<Awaited<ReturnType<Action>>>]>([
    ["it is set", async () => ok(true)],
    ["it is refused", async () => refusedWith("too_short", 9)],
    ["no answer came", () => Promise.reject(new TypeError("Failed to fetch"))],
  ])("no longer in what was sent, which Next keeps, once %s", async (_, answer) => {
    await read(person);
    await open(step);
    await type(password(), TYPED);
    const release = held(actions[step]);
    await press(submit());
    const form = actions[step].mock.calls[0]![1];
    expect(form.get("temporary_password")).toBe(TYPED);
    await release(answer() as never);
    expect(form.has("temporary_password")).toBe(false);
  });
});
