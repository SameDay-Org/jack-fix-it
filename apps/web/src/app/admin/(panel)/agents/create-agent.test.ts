// @vitest-environment jsdom
import type { TFunction } from "i18next";
import { UnrecognizedActionError } from "next/dist/client/components/unrecognized-action-error";
import { redirect } from "next/navigation";
import { act, Component, createElement, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { refresh } = vi.hoisted(() => ({ refresh: vi.fn() }));
vi.mock("next/navigation", async (original) => ({
  ...(await original<typeof import("next/navigation")>()),
  useRouter: () => ({ refresh }),
}));

import { getT } from "@/i18n/server";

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
  ok,
  press,
  pressInSafari,
  refusedWith,
  slowClipboard,
  submissions,
  type,
  TYPED,
  whereIs,
} from "./agents-test-helpers";
import type { AgentError, AgentField } from "./agents";
import { CreateAgent } from "./create-agent";
import { createText } from "./text";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const LOGIN = "ana.probe@example.com";
const NEW: Record<AgentField, string> = {
  first_name: "Ana",
  last_name: "Pérez",
  email: LOGIN,
  temporary_password: TYPED,
};
const FIELDS = Object.keys(NEW) as AgentField[];

const create = vi.fn() as Act<[form: FormData], { login: string }>;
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
const tree = (t: TFunction = KEYS) => {
  const props = { create, empty: "no agent yet", text: createText(t) };
  return createElement(Boundary, null, createElement(CreateAgent, props));
};

beforeEach(async () => {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  sent = submissions();
  await act(async () => root.render(tree()));
});
afterEach(async () => {
  sent.stop();
  expect(sent.byTheBrowser).not.toHaveBeenCalled();
  await act(async () => root.unmount());
  host.remove();
  for (const mock of [create, caught, refresh]) mock.mockReset();
  vi.restoreAllMocks();
});

const opener = () => buttonIn(host, "create.open");
const field = (name: AgentField) => find<HTMLInputElement>(host, `[name="${name}"]`);
const submit = () => find<HTMLButtonElement>(host, '[type="submit"]');
const sentencesOf = (name: AgentField) => described(field(name));
async function fill(
  typed: Partial<Record<AgentField, string>> = NEW,
  open = opener(),
): Promise<void> {
  await press(open);
  for (const name of FIELDS) if (typed[name] !== undefined) await type(field(name), typed[name]);
}
/** The form sent and the agent made, with their login and password on screen. */
async function made(login = LOGIN): Promise<void> {
  await fill();
  create.mockResolvedValueOnce(ok({ login }));
  await press(submit());
}

describe("the way to a new agent (#857)", () => {
  it("is one button until it is pressed: the server's HTML has no form to send by itself", () => {
    const html = renderToString(tree());
    expect(html).toContain("create.open");
    expect(html).not.toContain("<form");
    expect(html).not.toContain("<input");
    expect(host.querySelector("form")).toBeNull();
  });

  it("opens the form in the button's place, ready to type", async () => {
    await press(opener());
    expect(document.activeElement).toBe(field("first_name"));
    expect([...host.querySelectorAll("button")].map((button) => button.textContent)).not.toContain(
      "create.open",
    );
    expect(document.getElementById(find(host, "form").getAttribute("aria-labelledby")!)).toBe(
      find(host, "h2"),
    );
    // Nothing is said to be wrong yet, nor announced.
    expect(alerts(host)).toEqual([]);
    expect(host.querySelectorAll("[aria-invalid]")).toHaveLength(0);
  });

  it("asks for a name, a login, a language and a password, each by its name", async () => {
    await press(opener());
    const labels = [...host.querySelectorAll("label")].map((label) => {
      const control = document.getElementById(label.htmlFor) as HTMLInputElement;
      return [label.textContent, control.name, control.type, control.required];
    });
    expect(labels).toEqual([
      ["create.firstName", "first_name", "text", true],
      ["create.lastName", "last_name", "text", true],
      ["columns.email", "email", "email", true],
      ["create.language", "locale", "select-one", false],
      ["password.label", "temporary_password", "password", true],
    ]);
    // What the address is for, in the Foreman's order: the login first, then the Vault's sentence.
    expect(sentencesOf("email")).toEqual(["create.emailHelp", "mailbox"]);
    const language = find<HTMLSelectElement>(host, "select");
    expect([...language.options].map(({ value, lang }) => [value, lang])).toEqual([
      ["en", "en"],
      ["es", "es"],
    ]);
    expect(described(language)).toEqual(["create.languageHelp"]);
  });

  it("asks the browser to keep no copy of what is shown, and to take the password for no one's", async () => {
    await press(opener());
    const form = find<HTMLFormElement>(host, "form");
    // Shown, the password is a text field: without this Edge writes it to its profile, in clear.
    expect(form.getAttribute("autocomplete")).toBe("off");
    expect(field("temporary_password").autocomplete).toBe("new-password");
    expect(form.getAttribute("method")).toBe("post");
  });

  it("is left by Cancel, with nothing sent and nothing kept", async () => {
    await fill();
    // A key that is pressed by mistake does not throw away a form half filled in.
    await escape(field("email"));
    expect(field("email").value).toBe(LOGIN);
    await press(buttonIn(host, "cancel"));
    expect(host.querySelector("form")).toBeNull();
    expect(document.activeElement).toBe(opener());
    expect(create).not.toHaveBeenCalled();
    expect(whereIs(TYPED, host)).toEqual([]);
    await press(opener());
    expect(FIELDS.map((name) => field(name).value)).toEqual(["", "", "", ""]);
  });
});

describe("a team with no agent yet", () => {
  const nobody = () => host.textContent?.includes("no agent yet");

  it("says so, but not beside the form nor beside the agent that was just made", async () => {
    expect(nobody()).toBe(true);
    await press(opener());
    expect(nobody()).toBe(false);
    await press(buttonIn(host, "cancel"));
    expect(nobody()).toBe(true);

    await made();
    expect(nobody()).toBe(false);
    // The list has not been read again yet, and there is an agent.
    await press(buttonIn(host, "handover.done"));
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(nobody()).toBe(false);
  });
});

describe("before anything is sent", () => {
  it("names every field that is wrong at once, and reads out the first", async () => {
    await press(opener());
    await press(submit());
    expect(create).not.toHaveBeenCalled();
    expect(FIELDS.map((name) => sentencesOf(name)[0])).toEqual([
      "errors.first_name",
      "errors.last_name",
      "errors.email",
      "errors.temporary_password",
    ]);
    expect(FIELDS.map((name) => field(name).getAttribute("aria-invalid"))).toEqual(
      FIELDS.map(() => "true"),
    );
    // What the address is for is still tied to it, after what is wrong with it.
    expect(sentencesOf("email")).toEqual(["errors.email", "create.emailHelp", "mailbox"]);
    // One at a time: the others are read when their field is reached.
    expect(alerts(host)).toEqual(["errors.first_name"]);
    expect(document.activeElement).toBe(field("first_name"));
  });

  it("says the same thing again to the same mistake, or that press would not be heard", async () => {
    await fill({ ...NEW, email: "ana.probe" });
    await press(submit());
    const first = find(host, '[role="alert"]');
    await press(submit());
    expect(alerts(host)).toEqual(["errors.email"]);
    expect(find(host, '[role="alert"]')).not.toBe(first);
    expect(document.activeElement).toBe(field("email"));
  });

  it("goes to the first one that is wrong, and what is right stays", async () => {
    await fill({ ...NEW, email: "ana.probe", temporary_password: "" });
    await press(submit());
    expect(alerts(host)).toEqual(["errors.email"]);
    expect(document.activeElement).toBe(field("email"));
    expect(field("first_name").hasAttribute("aria-invalid")).toBe(false);
    expect(field("first_name").value).toBe("Ana");
  });
});

describe("sending it", () => {
  it("goes once, with what was typed, and says so while it is out", async () => {
    await fill();
    await press(buttonIn(host, "password.show"));
    const answer = held(create);
    // A double press: the second one comes before the page can say that it is sending.
    await act(async () => {
      submit().click();
      submit().click();
    });
    expect(create).toHaveBeenCalledTimes(1);
    expect(submit().textContent).toBe("create.submitting");
    expect([...host.querySelectorAll('[role="status"]')].at(-1)?.textContent).toBe(
      "create.submitting",
    );
    expect(submit().getAttribute("aria-disabled")).toBe("true");
    expect(submit().disabled).toBe(false);
    // Hidden again as it leaves, and none of it can change under way.
    expect(field("temporary_password").type).toBe("password");
    expect(changeable(find(host, "form"))).toEqual([]);

    await press(submit());
    await press(buttonIn(host, "cancel"));
    await press(buttonIn(host, "password.generate"));
    expect(field("temporary_password").value).toBe(TYPED);
    expect(create).toHaveBeenCalledTimes(1);
    expect(Object.fromEntries(create.mock.calls[0]![0])).toEqual({ ...NEW, locale: "en" });
    // A password manager can write in a locked field too: what was sent is what is handed over.
    field("temporary_password").value = "another one";
    await answer(ok({ login: LOGIN }));
    expect(find(host, "code").textContent).toBe(TYPED);
  });

  it("the language that shows is the one that was sent, and another can be chosen after a refusal", async () => {
    await fill();
    const language = () => find<HTMLSelectElement>(host, "select");
    language().value = "es";
    const answer = held(create);
    await press(submit());
    expect(create.mock.calls[0]![0].get("locale")).toBe("es");
    expect([language().value, language().disabled]).toEqual(["es", true]);
    await answer(refusedWith("email_taken"));
    expect([language().value, language().disabled]).toEqual(["es", false]);
    expect(changeable(find(host, "form"))).toEqual([
      "first_name",
      "last_name",
      "email",
      "locale",
      "temporary_password",
    ]);

    language().value = "en";
    create.mockResolvedValueOnce(ok({ login: LOGIN }));
    await press(submit());
    expect(create.mock.calls[1]![0].get("locale")).toBe("en");
  });

  it.each(["not_accepted", "forbidden", "unavailable", "unconfirmed"] as const)(
    "sent with Return from the language, which is then locked, it can be sent again after '%s'",
    async (error) => {
      await fill();
      const language = find<HTMLSelectElement>(host, "select");
      language.focus(); // Return on a list that is closed sends the form, on a Mac
      const answer = held(create);
      await act(async () => find<HTMLFormElement>(host, "form").requestSubmit());
      expect([language.disabled, document.activeElement]).toEqual([true, submit()]);
      await answer(refusedWith(error));
      expect(document.activeElement).toBe(submit());
      expect(language.disabled).toBe(error === "unconfirmed");
    },
  );

  it("sent with Enter from a field, the focus stays there", async () => {
    await fill();
    field("email").focus();
    const answer = held(create);
    await act(async () => find<HTMLFormElement>(host, "form").requestSubmit());
    expect(document.activeElement).toBe(field("email"));
    // A browser takes it from a field that is disabled; jsdom does not.
    expect(FIELDS.filter((name) => field(name).disabled)).toEqual([]);
    await answer(refusedWith("unavailable"));
    expect(document.activeElement).toBe(field("email"));
  });

  describe.each(["copies", "refuses"] as const)("a clipboard that %s it late (#889)", (end) => {
    /** The password copied, and what the page says of it once the clipboard has answered. */
    async function copied(meanwhile: () => Promise<void>) {
      await fill();
      const slow = slowClipboard();
      await press(buttonIn(host, "password.copy"));
      expect(slow.writeText.mock.calls).toEqual([[TYPED]]);
      await meanwhile();
      field("last_name").focus();
      await slow[end]();
      // Nobody is taken out of their field, and the password is neither shown nor selected.
      expect(document.activeElement).toBe(field("last_name"));
      expect(field("temporary_password").type).toBe("password");
      return find(host, '[role="status"]').textContent;
    }

    it("says nothing of the password that was typed since", async () => {
      expect(await copied(() => type(field("temporary_password"), "another one"))).toBe("");
    });

    it("says how it went to someone who only went on to another field", async () => {
      const line = end === "copies" ? "password.copied" : "password.copyFailed";
      expect(await copied(async () => undefined)).toBe(line);
    });
  });

  it("a copy that is refused while the agent is being created shows nothing, then or later", async () => {
    await fill();
    const slow = slowClipboard();
    // Asked for before the form is sent. In Safari neither button takes the focus.
    await pressInSafari(buttonIn(host, "password.copy"));
    const answer = held(create);
    await pressInSafari(submit());
    await slow.refuses();
    expect(document.activeElement).toBe(document.body);
    expect(field("temporary_password").type).toBe("password");
    await answer(refusedWith("email_taken"));
    expect(field("temporary_password").type).toBe("password");
    expect(document.activeElement).toBe(field("email"));
  });

  it.each<[AgentError, number | null, string, AgentField | null]>([
    ["email_taken", null, "errors.email_taken", "email"],
    ["too_short", 14, "errors.too_short 14", "temporary_password"],
    ["too_long", 128, "errors.too_long 128", "temporary_password"],
    ["not_accepted", null, "errors.not_accepted", null],
    ["forbidden", null, "errors.forbidden", null],
    ["unavailable", null, "errors.unavailable", null],
    ["unconfirmed", null, "errors.unconfirmed.create", null],
  ])("%s: says so where it is, and keeps everything typed", async (error, amount, said, at) => {
    await fill();
    create.mockResolvedValueOnce(refusedWith(error, amount));
    await press(submit());
    expect(alerts(host)).toEqual([said]);
    expect(FIELDS.filter((name) => field(name).hasAttribute("aria-invalid"))).toEqual(
      at === null ? [] : [at],
    );
    if (at !== null) {
      expect(document.activeElement).toBe(field(at));
      expect(sentencesOf(at)[0]).toBe(said);
    }
    expect(Object.fromEntries(FIELDS.map((name) => [name, field(name).value]))).toEqual(NEW);
    expect(refresh).not.toHaveBeenCalled();
  });

  it("no longer says what the last try came to while the next is under way", async () => {
    await fill();
    create.mockResolvedValueOnce(refusedWith("too_short", 14));
    await press(submit());
    const answer = held(create);
    await press(submit());
    expect(alerts(host)).toEqual([]);
    expect(host.querySelectorAll("[aria-invalid]")).toHaveLength(0);
    await answer(ok({ login: LOGIN }));
  });

  it.each([
    ["made", ok({ login: LOGIN }), "create.done"],
    ["refused", refusedWith("email_taken"), "errors.email_taken"],
  ] as const)("%s: leaves someone who is typing in a row there", async (_, comes, sentence) => {
    const typing = host.appendChild(document.createElement("textarea"));
    await fill();
    const answer = held(create);
    await press(submit());
    typing.focus();
    await answer(comes);
    expect(host.textContent).toContain(sentence);
    expect(document.activeElement).toBe(typing);
  });

  it("Generate answers a password that was refused, and the focus stays on it", async () => {
    await fill();
    create.mockResolvedValueOnce(refusedWith("too_short", 14));
    await press(submit());
    const generate = buttonIn(host, "password.generate");
    generate.focus();
    await press(generate);
    expect(alerts(host)).toEqual([]);
    expect(field("temporary_password").hasAttribute("aria-invalid")).toBe(false);
    expect(document.activeElement).toBe(generate);
  });

  it("a refusal alone is no reason to have the list read again (#887)", async () => {
    await fill();
    create.mockResolvedValueOnce(refusedWith("too_short", 14));
    await press(submit());
    await press(buttonIn(host, "cancel"));
    expect(host.querySelector("form")).toBeNull();
    expect(refresh).not.toHaveBeenCalled();
  });

  it("follows an answer that is another page: no error is said on the way", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    await fill();
    create.mockImplementationOnce(async () => redirect("/admin/login"));
    await press(submit());
    expect(caught).toHaveBeenCalledTimes(1);
    expect(String((caught.mock.calls[0]![0] as { digest?: string }).digest)).toContain(
      "/admin/login",
    );
    expect(host.textContent).toBe("another page");
  });

  it("a page older than the deploy that answers goes to the error screen", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    await fill();
    const unknown = new UnrecognizedActionError("Server Action was not found on the server.");
    create.mockRejectedValueOnce(unknown);
    await press(submit());
    expect(caught.mock.calls).toEqual([[unknown]]);
  });
});

describe("a request that never came back may have made the agent (#887)", () => {
  const everything = [...FIELDS.slice(0, 3), "locale", "temporary_password"];
  const language = () => find<HTMLSelectElement>(host, "select");
  const canChange = () => changeable(find(host, "form"));
  /** What each try carried: the form it was sent with loses the password once it is answered. */
  const tries: unknown[] = [];
  const answers = (answer: () => ReturnType<typeof create>) =>
    create.mockImplementationOnce((form) => {
      tries.push(Object.fromEntries(form));
      return answer();
    });
  const lost = () => Promise.reject(new TypeError("Failed to fetch"));

  /** Ana, with her mail in Spanish: sent, and never answered. */
  beforeEach(async () => {
    tries.length = 0;
    await fill();
    language().value = "es";
    answers(lost);
    await press(submit());
    expect(alerts(host)).toEqual(["errors.unconfirmed.create"]);
  });

  it("what is on screen stays what she was made with", async () => {
    // Nothing can change it, and an API that is still down settles nothing.
    for (const answer of [async () => refusedWith("unavailable"), lost]) {
      expect(canChange()).toEqual([]);
      await press(buttonIn(host, "password.generate"));
      answers(answer);
      await press(submit());
      expect(alerts(host)).toEqual(["errors.unconfirmed.create"]);
    }
    // The way to know: the API says that the address has an account. It may have had it before, too.
    answers(async () => refusedWith("email_taken"));
    await press(submit());
    expect(alerts(host)).toEqual(["errors.maybe_made"]);
    expect(document.activeElement).toBe(field("email"));
    const sentence = { ...NEW, locale: "es" };
    expect(tries).toEqual([sentence, sentence, sentence, sentence]);
    expect(FIELDS.map((name) => field(name).value)).toEqual(Object.values(NEW));
    expect(language().value).toBe("es");
    expect(caught).not.toHaveBeenCalled();
  });

  it("an address that has an account settles nothing: only another form makes another agent", async () => {
    // That one may be hers, whatever the next tries are told of anything but what was typed.
    for (const [error, sentence] of [
      ["email_taken", "errors.maybe_made"],
      ["unavailable", "errors.unavailable"],
      ["email_taken", "errors.maybe_made"],
      ["forbidden", "errors.forbidden"],
      ["email_taken", "errors.maybe_made"],
    ] as const) {
      answers(async () => refusedWith(error));
      await press(submit());
      expect(alerts(host)).toEqual([sentence]);
      await press(buttonIn(host, "password.generate"));
      expect([canChange(), field("temporary_password").value]).toEqual([[], TYPED]);
    }
    expect(tries).toEqual(Array.from({ length: 6 }, () => ({ ...NEW, locale: "es" })));
    // Cancel is the way on, and the next form knows nothing of this one.
    await press(buttonIn(host, "cancel"));
    await fill();
    expect(canChange()).toEqual(everything);
    answers(async () => refusedWith("email_taken"));
    await press(submit());
    expect(alerts(host)).toEqual(["errors.email_taken"]);
    expect(canChange()).toEqual(everything);
  });

  it.each(["too_short", "too_long", "not_accepted"] as const)(
    "a refusal of what was typed settles it, and it can be put right (%s)",
    async (error) => {
      answers(async () => refusedWith(error, 14));
      await press(submit());
      expect(canChange()).toEqual(everything);
      // None of the tries before can have made her: with another password, the account is only one
      // that was there.
      await press(buttonIn(host, "password.generate"));
      answers(async () => refusedWith("email_taken"));
      await press(submit());
      expect(alerts(host)).toEqual(["errors.email_taken"]);
    },
  );

  it("the fields look as locked as they are, while another try is out too", async () => {
    const locked = () =>
      everything.filter((name) =>
        find(host, `[name="${name}"]`).classList.contains("bg-panel-sunken"),
      );
    expect(locked()).toEqual(everything);
    let answer: (refusal: Awaited<ReturnType<typeof create>>) => void = () => undefined;
    answers(() => new Promise((resolve) => (answer = resolve)));
    await press(submit());
    expect(locked()).toEqual(everything);
    await act(async () => answer(refusedWith("email_taken")));
    expect(locked()).toEqual(everything);
    answers(async () => refusedWith("not_accepted"));
    await press(submit());
    expect(locked()).toEqual([]);
    // Each keeps the edge it has when it is refused.
    for (const name of FIELDS) {
      expect(field(name).classList).toContain("aria-invalid:border-panel-danger");
    }
  });

  it.each(["before another try", "beside the sentence that speaks of it"])(
    "meanwhile her password can be shown and copied (%s)",
    async (when) => {
      if (when !== "before another try") {
        answers(async () => refusedWith("email_taken"));
        await press(submit());
        expect(alerts(host)).toEqual(["errors.maybe_made"]);
      }
      const writeText = clipboard();
      await press(buttonIn(host, "password.copy"));
      expect(writeText.mock.calls).toEqual([[TYPED]]);
      await press(buttonIn(host, "password.show"));
      expect(field("temporary_password").type).toBe("text");
      expect(canChange()).toEqual([]);
    },
  );

  it.each(["email_taken", "too_short", "not_accepted", "forbidden", "unavailable"] as const)(
    "the list is read again once the form is left, whatever another try is told (%s)",
    async (error) => {
      answers(async () => refusedWith(error, 14));
      await press(submit());
      expect(refresh).not.toHaveBeenCalled();
      await press(buttonIn(host, "cancel"));
      expect(refresh).toHaveBeenCalledTimes(1);
      expect(document.activeElement).toBe(opener());
    },
  );

  it("it is read again when nothing else is tried, too: Cancel is never locked", async () => {
    await press(buttonIn(host, "cancel"));
    expect(host.querySelector("form")).toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("another try that makes her hands her password over, and the list is read once", async () => {
    answers(async () => ok({ login: LOGIN }));
    await press(submit());
    expect(find(host, "code").textContent).toBe(TYPED);
    expect(refresh).not.toHaveBeenCalled();
    await press(buttonIn(host, "handover.done"));
    expect(refresh).toHaveBeenCalledTimes(1);
  });
});

describe.each(["en", "es"] as const)(
  "the password below the sentence of it (%s, #887)",
  (locale) => {
    // "If this form created it, the password below is the right one": of the one that was sent, and
    // of no other. Looked at before anything else is sent, or a new answer would hide it.
    it.each(["typing", "Generate", "nothing"] as const)(
      "is still that one after %s",
      async (how) => {
        const t = await getT(locale);
        const words = createText(t);
        await act(async () => root.render(tree(t)));
        await fill(NEW, buttonIn(host, words.open));
        create.mockRejectedValueOnce(new TypeError("Failed to fetch"));
        await press(submit());
        create.mockResolvedValueOnce(refusedWith("email_taken"));
        await press(submit());
        const input = field("temporary_password");
        const generate = buttonIn(host, words.passwordField.generate);
        const said = () => ({ sentence: alerts(host), below: input.value });
        const right = { sentence: [words.errors.maybe_made], below: TYPED };
        expect(said()).toEqual(right);

        if (how === "typing" && !input.readOnly) await type(input, `${TYPED}2`);
        if (how === "Generate") await press(generate);
        expect(said()).toEqual(right);
        expect(changeable(find(host, "form"))).toEqual([]);
        expect(generate.getAttribute("aria-disabled")).toBe("true");
        expect(create).toHaveBeenCalledTimes(2);

        expect(refresh).not.toHaveBeenCalled();
        await press(buttonIn(host, words.cancel));
        expect(host.querySelector("form")).toBeNull();
        expect(refresh).toHaveBeenCalledTimes(1);
      },
    );
  },
);

describe("the agent is made", () => {
  it("shows the login the API stored and the password once, and only Done takes them away", async () => {
    await made("stored.probe@example.com");
    expect(host.querySelector("form")).toBeNull();
    expect(document.activeElement).toBe(find(host, "h2"));
    expect(find(host, "h2").textContent).toBe("create.done");
    expect(described(find(host, "h2"))).toEqual(["handover.oncecreate.share"]);
    expect([...host.querySelectorAll("dt")].map((name) => name.textContent)).toEqual([
      "columns.email",
      "password.label",
    ]);
    expect([...host.querySelectorAll("dd")].map((value) => value.textContent)).toEqual([
      "stored.probe@example.com",
      TYPED,
    ]);
    await escape(find(host, "h2"));
    expect(find(host, "code").textContent).toBe(TYPED);
    // The list is asked for only once the password is off the page: see `actions.ts`.
    expect(refresh).not.toHaveBeenCalled();

    await press(buttonIn(host, "handover.done"));
    expect(host.querySelector("section")).toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(opener());
  });

  it("has the list read again too when they leave by a link instead of Done", async () => {
    await made();
    expect(refresh).not.toHaveBeenCalled();
    await act(async () => root.render("another page"));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("is told to someone who only clicked on the page while they waited", async () => {
    host.tabIndex = -1; // as the panel's <main>: a click on text gives it the focus
    await fill();
    const answer = held(create);
    await press(submit());
    host.focus();
    await answer(ok({ login: LOGIN }));
    expect(document.activeElement).toBe(find(host, "h2"));
  });

  it("copies the password exactly, and says so without it", async () => {
    const writeText = clipboard();
    await made();
    await press(buttonIn(host, "handover.copy"));
    expect(writeText.mock.calls).toEqual([[TYPED]]);
    expect([...host.querySelectorAll('[role="status"]')].at(-1)?.textContent).toBe(
      "password.copied",
    );
  });
});

describe("where the password is", () => {
  it("only in its field, then only in the one place to read it, and nowhere once Done is pressed", async () => {
    const printed = (["log", "info", "warn", "error", "debug"] as const).map((method) =>
      vi.spyOn(console, method).mockImplementation(() => undefined),
    );
    await fill();
    expect(whereIs(TYPED, host)).toEqual(["fields"]);
    await press(buttonIn(host, "password.show"));
    expect(whereIs(TYPED, host)).toEqual(["fields"]);
    create.mockResolvedValueOnce(ok({ login: LOGIN }));
    await press(submit());
    // On screen now, so React has it too: this look does find what is there.
    expect(whereIs(TYPED, host)).toEqual(["markup", "react"]);

    await press(buttonIn(host, "handover.done"));
    expect(whereIs(TYPED, host)).toEqual([]);
    for (const print of printed) expect(print).not.toHaveBeenCalled();
  });

  it("after a refusal, with the form and as long as the form", async () => {
    await fill();
    create.mockResolvedValueOnce(refusedWith("too_short", 14));
    await press(submit());
    // React keeps what a form was sent with while that form is there (`useFormStatus`).
    expect(whereIs(TYPED, host)).toEqual(["fields", "react"]);
    await press(buttonIn(host, "cancel"));
    expect(whereIs(TYPED, host)).toEqual([]);
  });

  it("no longer in what was sent, which Next keeps, once the answer is in", async () => {
    await fill();
    const answer = held(create);
    await press(submit());
    const form = create.mock.calls[0]![0];
    expect(form.get("temporary_password")).toBe(TYPED);
    await answer(refusedWith("email_taken"));
    expect(form.has("temporary_password")).toBe(false);
    // What is still in the form can be sent again.
    expect(field("temporary_password").value).toBe(TYPED);
  });
});
