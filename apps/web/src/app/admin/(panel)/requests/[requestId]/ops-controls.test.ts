// @vitest-environment jsdom
// @vitest-environment-options { "url": "http://localhost/admin/requests/r1" }
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { refresh } = vi.hoisted(() => ({ refresh: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh }) }));

import { MARK_COOKIE, markOf } from "../../agents/mark";
import { OPS_ERRORS, type OpsState } from "../ops";
import { ActionBar, type ActionBarText, FollowupDone, KeptDoneRefusal } from "./ops-controls";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const TEXT: ActionBarText = {
  saving: "Saving…",
  saved: "Saved.",
  cancel: "Cancel",
  errors: Object.fromEntries(
    OPS_ERRORS.map((code) => [code, `ERROR:${code}`]),
  ) as ActionBarText["errors"],
  label: "Actions on this request",
  note: { open: "Add note", label: "Internal note", submit: "Save note" },
  contacted: { press: "Mark contacted" },
  classify: { open: "Classify", label: "Category", submit: "Save category" },
  followup: {
    open: "Schedule follow-up",
    day: "Day",
    time: "Time",
    zone: "Day and time in Eastern Time.",
    note: "What to do",
    assignee: "Assigned to",
    me: "Me",
    noName: "No name",
    submit: "Schedule",
  },
};
const SELF = "6f1c2a1e-1111-4222-8333-944455556666";
const CATEGORIES = [
  { id: "c1", name: "Handyman" },
  { id: "c2", name: "Painting" },
];

type FormAction = (previous: OpsState, form: FormData) => Promise<OpsState>;

/** An action that waits until the test ends it, recording each call. */
function pending() {
  let finish: (state: OpsState) => void = () => {};
  let fail: (error: Error) => void = () => {};
  const action = vi.fn<FormAction>(
    () =>
      new Promise<OpsState>((resolve, reject) => {
        finish = resolve;
        fail = reject;
      }),
  );
  return { action, finish: (state: OpsState) => finish(state), fail: (e: Error) => fail(e) };
}

let root: Root;
let container: HTMLDivElement;

beforeEach(() => {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  refresh.mockReset();
});

function barProps(): Parameters<typeof ActionBar>[0] {
  const idle = vi.fn<FormAction>(async () => ({ error: null, saved: true }));
  return {
    allowed: true,
    heldText: "Sam holds this request: take it to act on it.",
    addNote: idle,
    markContacted: async () => ({ error: null, saved: true }),
    classify: idle,
    schedule: idle,
    contacted: false,
    canClassify: true,
    categories: CATEGORIES,
    currentCategoryId: "c2",
    staff: null,
    // A list that is asked for now: its request carries the mark that this browser has.
    staffMark: markOf(document.cookie.split(`${MARK_COOKIE}=`)[1]),
    selfId: SELF,
    days: { min: "2026-11-19", max: "2026-12-19" },
    text: TEXT,
  };
}

/** The bar of the page's script: another one after a page is loaded anew. */
let Bar = ActionBar;

async function mount(props: Partial<Parameters<typeof ActionBar>[0]> = {}): Promise<void> {
  await act(async () => root.render(createElement(Bar, { ...barProps(), ...props })));
}

function button(label: string): HTMLButtonElement {
  const found = [...container.querySelectorAll("button")].find((b) => b.textContent === label);
  if (!found) throw new Error(`no button ${label}`);
  return found;
}

function field(label: string): HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement {
  const tag = [...container.querySelectorAll("label")].find((l) => l.textContent === label);
  const target = tag && document.getElementById(tag.htmlFor);
  if (!target) throw new Error(`no field ${label}`);
  return target as HTMLInputElement;
}

async function type(target: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const proto = target instanceof HTMLTextAreaElement ? HTMLTextAreaElement : HTMLInputElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto.prototype, "value")?.set?.call(target, value);
    target.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function click(target: HTMLElement) {
  await act(async () => target.click());
}

async function key(target: Element, name: string) {
  await act(async () => {
    target.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true }));
  });
}

function alert(): string | null | undefined {
  return container.querySelector('[role="alert"]')?.textContent;
}

describe("the action bar", () => {
  it("opens one form at a time, and gives the focus back to its button when it closes", async () => {
    await mount();
    await click(button("Add note"));
    expect(button("Add note").getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement).toBe(field("Internal note"));
    await click(button("Classify"));
    expect(container.querySelector("textarea")).toBeNull();
    expect(field("Category").value).toBe("c2");
    await key(field("Category"), "Escape");
    expect(container.querySelector("select")).toBeNull();
    expect(document.activeElement).toBe(button("Classify"));
    await click(button("Add note"));
    await click(button("Cancel"));
    expect(document.activeElement).toBe(button("Add note"));
  });

  it("offers neither Classify nor Mark contacted when the page says not to", async () => {
    await mount({ canClassify: false, contacted: true });
    const labels = [...container.querySelectorAll("button")].map((b) => b.textContent);
    expect(labels).toEqual(["Add note", "Schedule follow-up"]);
  });
});

describe("a note", () => {
  it("is sent once per press, keeps its text on a refusal and clears only once saved", async () => {
    const { action, finish } = pending();
    await mount({ addNote: action });
    await click(button("Add note"));
    await type(field("Internal note") as HTMLTextAreaElement, "Called, no answer.");
    expect(container.textContent).toContain("18 / 2000");
    await click(button("Save note"));
    await click(button("Save note"));
    await act(async () => button("Save note").closest("form")?.requestSubmit());
    expect(action).toHaveBeenCalledTimes(1);
    expect(Object.fromEntries(action.mock.calls[0]![1].entries())).toEqual({
      body: "Called, no answer.",
    });
    expect(button("Save note").getAttribute("aria-disabled")).toBe("true");

    await act(async () => finish({ error: "request_held", saved: false }));
    expect(alert()).toBe("ERROR:request_held");
    expect((field("Internal note") as HTMLTextAreaElement).value).toBe("Called, no answer.");

    await click(button("Save note"));
    await act(async () => finish({ error: null, saved: true }));
    expect(action).toHaveBeenCalledTimes(2);
    expect((field("Internal note") as HTMLTextAreaElement).value).toBe("");
    const form = button("Save note").closest("form");
    expect(form?.querySelector('[role="status"]')?.textContent).toBe("Saved.");
  });

  it("is never sent again by itself when the request does not answer: the card is read again", async () => {
    const { action, fail } = pending();
    await mount({ addNote: action });
    await click(button("Add note"));
    await type(field("Internal note") as HTMLTextAreaElement, "n");
    await click(button("Save note"));
    await act(async () => fail(new TypeError("Failed to fetch")));
    expect(action).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(alert()).toBe("ERROR:unconfirmed");
    expect((field("Internal note") as HTMLTextAreaElement).value).toBe("n");
  });
});

describe("a refusal the card's refresh would hide", () => {
  it("is still said once the card shows the request held by another agent", async () => {
    const { action, finish } = pending();
    await mount({ addNote: action });
    await click(button("Add note"));
    await type(field("Internal note") as HTMLTextAreaElement, "Trying to reach them.");
    await click(button("Save note"));
    await act(async () => finish({ error: "request_held", saved: false }));
    // The server action read the card again: another agent holds it now.
    await mount({ addNote: action, allowed: false });
    expect(container.querySelector('[role="group"]')).toBeNull();
    expect(container.textContent).toContain("Sam holds this request: take it to act on it.");
    expect(alert()).toBe("ERROR:request_held");
  });

  it("shows who holds the request, and no button, when the reader may not act", async () => {
    await mount({ allowed: false });
    expect(container.querySelectorAll("button")).toHaveLength(0);
    expect(container.textContent).toBe("Sam holds this request: take it to act on it.");
  });
});

describe("a follow-up", () => {
  it("names the business time zone, and sends day, time and note", async () => {
    const schedule = vi.fn<FormAction>(async () => ({ error: null, saved: true }));
    await mount({ schedule });
    await click(button("Schedule follow-up"));
    expect(container.textContent).toContain("Day and time in Eastern Time.");
    const day = field("Day") as HTMLInputElement;
    expect([day.min, day.max]).toEqual(["2026-11-19", "2026-12-19"]);
    await type(day, "2026-11-20");
    await type(field("Time") as HTMLInputElement, "09:30");
    await type(field("What to do") as HTMLTextAreaElement, "Call back.");
    expect(container.querySelector("select")).toBeNull(); // an agent's form: no assignee
    await click(button("Schedule"));
    expect(Object.fromEntries(schedule.mock.calls[0]![1].entries())).toEqual({
      day: "2026-11-20",
      time: "09:30",
      note: "Call back.",
    });
  });

  it("lets an admin give it to another staff member, themselves by default", async () => {
    await mount({
      staff: [
        { id: SELF, name: "Probe" },
        { id: "a9e07f3a-1111-4222-8333-944455556681", name: "Sam" },
      ],
    });
    await click(button("Schedule follow-up"));
    const assignee = field("Assigned to") as HTMLSelectElement;
    expect(assignee.value).toBe(SELF);
    expect([...assignee.options].map((option) => option.textContent)).toEqual(["Me", "Sam"]);
  });
});

/** The page these tests run in, as Vitest hands it over. */
declare const jsdom: { reconfigure(settings: { url: string }): void };

describe("whom a follow-up can be given to, once the API has refused someone (#726)", () => {
  const SAM = { id: "a9e07f3a-1111-4222-8333-944455556681", name: "Sam" };
  const JO = { id: "b9e07f3a-1111-4222-8333-944455556682", name: "Jo" };
  const ME = { id: SELF, name: "Probe" };
  const ALL = [ME, SAM, JO];
  const WRITTEN = ["2026-11-20", "10:30", "Call about the photos"];
  type Props = Partial<Parameters<typeof ActionBar>[0]>;

  const picker = () => field("Assigned to") as HTMLSelectElement;
  /** Whom the list lets them choose; the one that is shown may be none of these. */
  const offered = () =>
    [...picker().options].filter((one) => !one.hidden && !one.disabled).map((one) => one.text);
  const shown = () => picker().selectedOptions[0]?.text;
  const written = () => ["Day", "Time", "What to do"].map((label) => field(label).value);
  const form = () => click(button("Schedule follow-up"));
  const pick = (id: string) =>
    act(async () => {
      picker().value = id;
      picker().dispatchEvent(new Event("change", { bubbles: true }));
    });
  /** The card is gone and comes again: another page, then this one, or Back. */
  const again = async (props: Props) => {
    await act(async () => root.unmount());
    root = createRoot(container);
    await mount(props);
    await form();
  };
  /** A form with Sam in it, sent and not answered yet. */
  async function sent(props: Props = {}) {
    const { action, finish } = pending();
    const list = { ...barProps(), staff: ALL, schedule: action, ...props };
    await mount(list);
    await form();
    await type(field("Day") as HTMLInputElement, WRITTEN[0]!);
    await type(field("Time") as HTMLInputElement, WRITTEN[1]!);
    await type(field("What to do") as HTMLTextAreaElement, WRITTEN[2]!);
    await pick(SAM.id);
    await click(button("Schedule"));
    return {
      list,
      asked: () => action.mock.calls.map(([, data]) => data.get("assigned_to")),
      refuse: (error: OpsState["error"] = "assignee_lacks_permission") =>
        act(async () => finish({ error, saved: false })),
    };
  }

  it.each(["assignee_lacks_permission", "assignee_not_staff"] as const)(
    "offers them no more after %s, in this form or a new one, and keeps what was written",
    async (error) => {
      const { asked, refuse } = await sent();
      expect(offered()).toEqual(["Me", "Sam", "Jo"]);
      await refuse(error);
      expect(alert()).toBe(`ERROR:${error}`);
      expect(offered()).toEqual(["Me", "Jo"]);
      // Still the one it says: nobody else is put in their place without a word.
      expect(shown()).toBe("Sam");
      expect(written()).toEqual(WRITTEN);

      await pick(SELF);
      expect(offered()).toEqual(["Me", "Jo"]);
      expect(picker().options).toHaveLength(2);
      expect(written()).toEqual(WRITTEN);

      await form();
      expect(container.querySelector("select")).toBeNull();
      await form();
      expect([shown(), ...written()]).toEqual(["Me", "", "", ""]);
      expect(offered()).toEqual(["Me", "Jo"]);
      expect(asked()).toEqual([SAM.id]);
    },
  );

  it("sends whom it shows: the API decides again, and nothing is sent by itself", async () => {
    const { asked, refuse } = await sent();
    await refuse();
    expect(asked()).toEqual([SAM.id]);
    await click(button("Schedule"));
    expect(asked()).toEqual([SAM.id, SAM.id]);
    await refuse();
    expect(alert()).toBe("ERROR:assignee_lacks_permission");
  });

  it("goes by whom it was sent with, not by who is chosen when the answer comes", async () => {
    const { refuse } = await sent();
    await pick(JO.id);
    await refuse();
    expect(shown()).toBe("Jo");
    expect(offered()).toEqual(["Me", "Jo"]);
    expect(written()).toEqual(WRITTEN);
  });

  it("knows it in a new form too when the first was closed before its answer", async () => {
    const { refuse } = await sent();
    await form();
    await form();
    expect(offered()).toEqual(["Me", "Sam", "Jo"]);
    await refuse();
    expect(offered()).toEqual(["Me", "Jo"]);
  });

  it.each(["followup_due_out_of_range", "rate_limited", "unconfirmed", "unavailable"] as const)(
    "offers them as before after %s, which is not about them",
    async (error) => {
      const { refuse } = await sent();
      await refuse(error);
      expect(offered()).toEqual(["Me", "Sam", "Jo"]);
      expect(shown()).toBe("Sam");
    },
  );

  it("goes by when a list was asked for, not by when it is drawn: one in flight, or the one Back brings", async () => {
    const { list, refuse } = await sent();
    await refuse();
    // The answer of another action, sent before this one was refused.
    await mount({ ...list, staff: [...ALL] });
    expect(offered()).toEqual(["Me", "Jo"]);
    await again(list);
    expect(offered()).toEqual(["Me", "Jo"]);
    // Asked for since: they have it again. And the old one still does not know.
    await again({ staff: ALL });
    expect(offered()).toEqual(["Me", "Sam", "Jo"]);
    await again(list);
    expect(offered()).toEqual(["Me", "Jo"]);
  });

  it("is about the person: another request's card with an older list does not offer them either", async () => {
    const { list, refuse } = await sent();
    await refuse();
    await again({ ...list, heldText: "another card" });
    expect(offered()).toEqual(["Me", "Jo"]);
  });

  it.each([
    ["without them", [ME, JO], ["Me", "Jo"]],
    ["that could not be read", null, ["Me"]],
  ])("keeps whom they chose when a list comes %s", async (_, staff, others) => {
    const { asked, refuse } = await sent();
    await refuse("rate_limited");
    await mount({
      ...barProps(),
      staff,
      schedule: vi.fn<FormAction>(async () => ({ error: null, saved: true })),
    });
    expect(shown()).toBe("Sam");
    expect(offered()).toEqual(others);
    expect(picker().value).toBe(SAM.id);
    expect(new FormData(picker().form!).get("assigned_to")).toBe(SAM.id);
    // A browser leaves a disabled one out of what it sends; jsdom does not.
    expect(picker().selectedOptions[0]!.disabled).toBe(false);
    expect(written()).toEqual(WRITTEN);
    expect(asked()).toEqual([SAM.id]);
  });

  describe("again, after a list that had them back", () => {
    const LOADED = [
      ["the queue", "/admin/queue?tab=all"],
      ["the card itself", "/admin/requests/r1"],
      ["another request's card", "/admin/requests/r2"],
      ["the team's page", "/admin/agents"],
    ] as const;
    const CLOCK = [
      ["set back", -60_000],
      ["standing still", 0],
      ["going on", 60_000],
    ] as const;
    const START = 1_900_000_000_000;

    /**
     * A page loaded from the server, with a script that knows nothing yet. In Chromium, what
     * `document.cookie` shows is that page's from then on, whatever its links open.
     */
    async function load(path: string) {
      await act(async () => root.unmount());
      root = createRoot(container);
      jsdom.reconfigure({ url: `http://localhost${path}` });
      vi.resetModules();
      Bar = (await import("./ops-controls")).ActionBar;
    }
    /** The card as it is asked for now: with the mark the browser sends, seen by the page or not. */
    function asked(): Props {
      const here = window.location.href;
      jsdom.reconfigure({ url: "http://localhost/admin/requests/r1" });
      const { staffMark } = barProps();
      jsdom.reconfigure({ url: here });
      return { staff: ALL, staffMark };
    }
    const offers = async (list: Props) => {
      await again(list);
      return offered().includes("Sam");
    };

    beforeEach(() => {
      jsdom.reconfigure({ url: "http://localhost/admin/requests/r1" });
      document.cookie = `${MARK_COOKIE}=; Path=/admin/requests; Max-Age=0`;
      vi.useFakeTimers({ toFake: ["Date"], now: START });
    });
    afterEach(() => {
      vi.useRealTimers();
      jsdom.reconfigure({ url: "http://localhost/admin/requests/r1" });
      Bar = ActionBar;
    });

    describe.each(LOADED)("from %s", (_, path) => {
      it.each(
        CLOCK.flatMap(([clock, moved]) => [
          [clock, "", moved, false] as const,
          [clock, ", the queue loaded again in between", moved, true] as const,
        ]),
      )("they are not offered, the clock %s%s", async (_clock, _reload, moved, reload) => {
        await load(path);
        const first = asked();
        await (await sent(first)).refuse();
        expect(offered()).toEqual(["Me", "Jo"]);
        const second = asked();
        expect(await offers(second)).toBe(true);
        if (reload) await load("/admin/queue");
        await act(async () => root.unmount());
        root = createRoot(container);

        // Twice, for the clock that stays where it is put.
        const lists = [first, second];
        for (const time of [START + moved, START + moved]) {
          const { refuse } = await sent(lists.at(-1));
          await pick(SELF);
          vi.setSystemTime(time);
          await refuse();
          expect(offered()).toEqual(["Me", "Jo"]);
          expect(written()).toEqual(WRITTEN);
          await form();
          await form();
          expect(offered()).toEqual(["Me", "Jo"]);
          // Back, to any of the lists from before, on this card or another one's.
          for (const list of lists) {
            expect(await offers(list)).toBe(false);
            expect(await offers({ ...list, heldText: "another card" })).toBe(false);
          }
          lists.push(asked());
          expect(await offers(lists.at(-1)!)).toBe(true);
          await act(async () => root.unmount());
          root = createRoot(container);
        }
      });
    });

    it("goes by a list that came once the form was closed too: another tab has marked its request", async () => {
      await load("/admin/queue");
      const { refuse } = await sent(asked());
      await form();
      document.cookie = `${MARK_COOKIE}=${START + 60_000}; Path=/admin/requests`;
      const newer = asked();
      await mount(newer);
      await refuse();
      expect(await offers(newer)).toBe(false);
      expect(await offers(asked())).toBe(true);
    });
  });
});

describe("one-press actions", () => {
  it("sends Mark contacted once however often it is pressed while out", async () => {
    let finish: (state: OpsState) => void = () => {};
    const markContacted = vi.fn(() => new Promise<OpsState>((resolve) => (finish = resolve)));
    await mount({ markContacted });
    await click(button("Mark contacted"));
    await click(button("Mark contacted"));
    expect(markContacted).toHaveBeenCalledTimes(1);
    await act(async () => finish({ error: null, saved: true }));
    expect(container.textContent).toContain("Saved.");
  });

  it("sends Mark done once, and says why it was refused", async () => {
    let finish: (state: OpsState) => void = () => {};
    const done = vi.fn(() => new Promise<OpsState>((resolve) => (finish = resolve)));
    await act(async () =>
      root.render(
        createElement(FollowupDone, { id: "f1", action: done, label: "Mark done", text: TEXT }),
      ),
    );
    await click(button("Mark done"));
    await click(button("Mark done"));
    expect(done).toHaveBeenCalledTimes(1);
    await act(async () => finish({ error: "forbidden", saved: false }));
    expect(alert()).toBe("ERROR:forbidden");
  });
});

describe("a Mark done refusal once the refresh takes the row away (#499 round 1)", () => {
  /** The list as the page renders it: the follow-ups still offering the button, each with one. */
  async function list(offered: string[], done: () => Promise<OpsState>) {
    await act(async () =>
      root.render(
        createElement(
          KeptDoneRefusal,
          { offered, text: TEXT },
          ...offered.map((id) =>
            createElement(FollowupDone, {
              key: id,
              id,
              action: done,
              label: "Mark done",
              text: TEXT,
            }),
          ),
        ),
      ),
    );
  }
  const alerts = () => [...container.querySelectorAll('[role="alert"]')].map((n) => n.textContent);

  it("says it once in the row while the row stays, and keeps saying it when the row goes", async () => {
    // A demoted admin presses Mark done on another's follow-up: 403, and the card read again
    // shows only their own, so the row (and the message in it) is gone.
    const done = vi.fn(async (): Promise<OpsState> => ({ error: "forbidden", saved: false }));
    await list(["f1", "f2"], done);
    await click(button("Mark done"));
    expect(alerts()).toEqual(["ERROR:forbidden"]);
    await list(["f2"], done);
    expect(alerts()).toEqual(["ERROR:forbidden"]);
    await list([], done);
    expect(alerts()).toEqual(["ERROR:forbidden"]);
  });

  it("clears the kept message once a later Mark done goes through", async () => {
    const refused = vi.fn(async (): Promise<OpsState> => ({ error: "forbidden", saved: false }));
    await list(["f1"], refused);
    await click(button("Mark done"));
    await list([], refused);
    expect(alerts()).toEqual(["ERROR:forbidden"]);
    const ok = vi.fn(async (): Promise<OpsState> => ({ error: null, saved: true }));
    await list(["f2"], ok);
    // The kept message stays until the next press answers.
    expect(alerts()).toEqual(["ERROR:forbidden"]);
    await click(button("Mark done"));
    expect(alerts()).toEqual([]);
    expect(container.textContent).toContain("Saved.");
  });
});

describe("posting, never a GET (#750)", () => {
  const forms = (html: string) => html.match(/<form[^>]*>/g) ?? [];

  it("in the server's HTML, Mark contacted and Mark done post and wait for the script", () => {
    const bar = renderToStaticMarkup(createElement(ActionBar, barProps()));
    const done = renderToStaticMarkup(
      createElement(FollowupDone, { id: "f1", action: vi.fn(), label: "Mark done", text: TEXT }),
    );

    // The bar's panels are closed: its one form is Mark contacted's.
    for (const html of [bar, done]) {
      expect(forms(html)).toEqual([expect.stringContaining('method="post"')]);
      // Its one submit button waits for the script; the panel openers are plain buttons.
      expect(html.match(/<button[^>]*type="submit"[^>]*>/g)).toEqual([
        expect.stringMatching(/\sdisabled=""/),
      ]);
    }
  });

  it("in the browser, every form posts and the presses work", async () => {
    await mount();
    expect(button("Mark contacted").disabled).toBe(false);
    const methods = [button("Mark contacted").closest("form")?.getAttribute("method")];
    for (const opener of [TEXT.note.open, TEXT.classify.open, TEXT.followup.open]) {
      await click(button(opener));
      const panel = document.getElementById(button(opener).getAttribute("aria-controls") ?? "");
      methods.push(panel?.querySelector("form")?.getAttribute("method"));
    }
    expect(methods).toEqual(["post", "post", "post", "post"]);
  });
});
