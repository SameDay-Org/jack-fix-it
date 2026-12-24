import { describe, expect, it } from "vitest";

import { AMOUNT, typedIn } from "../../change-password/change";
import {
  fill,
  type NewAgent,
  newAgentIn,
  NAME,
  nameOf,
  passwordBack,
  type PasswordBack,
  passwordShown,
  type PasswordShown,
  personOf,
  type TeamMember,
} from "./agents";

const AT = "2026-12-01T10:00:00Z";
type InviteState = NonNullable<TeamMember["invite"]>["state"];
const invite = (state: InviteState): TeamMember["invite"] => ({
  state,
  sent_at: AT,
  expires_at: AT,
  accepted_at: state === "accepted" ? AT : null,
});

describe("what the list says of a password (#857)", () => {
  // The API answers `own` for every account whose password is not a temporary one, and that
  // includes an agent who was invited and never chose any. Last: what works again when the
  // account is turned on again.
  type Case = [
    string,
    TeamMember["password_state"],
    TeamMember["invite"],
    PasswordShown,
    PasswordBack,
  ];
  it.each<Case>([
    ["a password of their own", "own", null, "own", "own"],
    ["an invite they accepted, so the password is theirs", "own", invite("accepted"), "own", "own"],
    ["an invite still to be used", "own", invite("pending"), "invite_pending", "none"],
    ["an invite that ran out", "own", invite("expired"), "invite_expired", "none"],
    ["an invite an admin took back: no password", "own", invite("revoked"), "none", "none"],
    ["a temporary password", "temporary", null, "temporary", "temporary"],
    ["one that ran out", "temporary_expired", null, "temporary_expired", "none"],
    // A temporary password was set since: it is what counts, whatever is left of the invite.
    ["one set over an old invite", "temporary", invite("pending"), "temporary", "temporary"],
  ])("%s", (_, password_state, sent, shown, back) => {
    const password = passwordShown({ password_state, invite: sent });
    expect(password).toBe(shown);
    expect(passwordBack(password)).toBe(back);
  });
});

describe("someone on the team, as their row draws them", () => {
  const VIEWER = "3c1e0f3a-2222-4333-8444-000000000000";
  const ANA: TeamMember = {
    id: "3c1e0f3a-2222-4333-8444-000000000001",
    first_name: "Ana",
    last_name: "Pérez",
    email: "ana.probe@example.com",
    role: "agent",
    status: "active",
    created_at: AT,
    invite: null,
    password_state: "temporary",
    permissions: [],
  };

  it("is who they are and their facts, and nothing else of what the API sends", () => {
    expect(personOf(ANA, VIEWER)).toEqual({
      id: ANA.id,
      name: "Ana Pérez",
      email: "ana.probe@example.com",
      role: "agent",
      own: false,
      active: true,
      password: "temporary",
      manageable: true,
    });
  });

  it.each<[string, Partial<TeamMember>, { active: boolean; manageable: boolean }]>([
    ["an agent who is on", {}, { active: true, manageable: true }],
    ["an agent who is off", { status: "suspended" }, { active: false, manageable: true }],
    // The API answers 404 for these: nothing here could go through.
    ["an agent in any other state", { status: "deleted" }, { active: false, manageable: false }],
    ["another admin", { role: "admin" }, { active: true, manageable: false }],
    [
      "an admin who is off",
      { role: "admin", status: "suspended" },
      { active: false, manageable: false },
    ],
  ])("%s", (_, changed, expected) => {
    expect(personOf({ ...ANA, ...changed }, VIEWER)).toMatchObject({ own: false, ...expected });
  });

  it("is never changed by the one who looks", () => {
    expect(personOf({ ...ANA, id: VIEWER, role: "admin" }, VIEWER)).toMatchObject({ own: true });
    // Even if the API said that the viewer is an agent: this page would end their own session.
    expect(personOf({ ...ANA, id: VIEWER }, VIEWER)).toMatchObject({
      own: true,
      manageable: false,
    });
  });
});

describe("the new agent a form holds", () => {
  const TYPED = {
    first_name: "Ana",
    last_name: "Pérez",
    email: "ana.probe@example.com",
    locale: "es",
    temporary_password: " typed+probe&4821 ñ ",
  };
  function form(changed: Partial<Record<keyof typeof TYPED, string | null>> = {}): FormData {
    const data = new FormData();
    for (const [name, value] of Object.entries({ ...TYPED, ...changed })) {
      if (value !== null) data.set(name, value);
    }
    return data;
  }

  it("is sent as the API takes it, the password exactly as typed", () => {
    expect(newAgentIn(form())).toEqual<NewAgent>({
      first_name: "Ana",
      last_name: "Pérez",
      email: "ana.probe@example.com",
      locale: "es",
      temporary_password: TYPED.temporary_password,
    });
  });

  it("loses the spaces around a name and an address, never those of a password", () => {
    const typed = form({
      first_name: "  Ana ",
      last_name: " Pérez  ",
      email: " ana.probe@example.com ",
    });
    expect(newAgentIn(typed)).toMatchObject({
      first_name: "Ana",
      last_name: "Pérez",
      email: "ana.probe@example.com",
      temporary_password: TYPED.temporary_password,
    });
  });

  it("names every field that is wrong, in the form's order", () => {
    const empty = form({ first_name: "", last_name: " ", email: "", temporary_password: "" });
    expect(newAgentIn(empty)).toEqual(["first_name", "last_name", "email", "temporary_password"]);
    expect(newAgentIn(new FormData())).toEqual([
      "first_name",
      "last_name",
      "email",
      "temporary_password",
    ]);
  });

  it.each([
    ["a name without a letter", { first_name: "305" }, "first_name"],
    ["an address that is none", { email: "ana.probe" }, "email"],
    ["no password", { temporary_password: "" }, "temporary_password"],
  ])("refuses %s", (_, changed, field) => {
    expect(newAgentIn(form(changed))).toEqual([field]);
  });

  it("leaves the password's length to the API, which is the one that knows it", () => {
    expect(newAgentIn(form({ temporary_password: "x" }))).toMatchObject({
      temporary_password: "x",
    });
    const spaces = "          ";
    expect(newAgentIn(form({ temporary_password: spaces }))).toMatchObject({
      temporary_password: spaces,
    });
  });

  it("writes to nobody in a language the form does not offer", () => {
    expect(newAgentIn(form({ locale: "fr" }))).toMatchObject({ locale: "en" });
    expect(newAgentIn(form({ locale: null }))).toMatchObject({ locale: "en" });
  });

  it("reads a file sent in a field's place as nothing typed", () => {
    const data = form();
    data.set("temporary_password", new File(["probe"], "probe.txt"));
    expect(typedIn(data, "temporary_password")).toBe("");
    expect(newAgentIn(data)).toEqual(["temporary_password"]);
  });
});

describe("the sentences about someone", () => {
  it("takes a name as it is, whatever is in it", () => {
    const sentence = `${NAME} is off. ${NAME}: ${AMOUNT}.`;
    expect(fill(sentence, "Ana Pérez", 12)).toBe("Ana Pérez is off. Ana Pérez: 12.");
    // `$&` and `$1` mean something to a replacement that is not a function.
    expect(fill(sentence, "$& $1 $$", 12)).toBe("$& $1 $$ is off. $& $1 $$: 12.");
  });

  it("calls someone by their name, or by their address when the account has none", () => {
    const email = "ana.probe@example.com";
    expect(nameOf({ first_name: "Ana", last_name: "Pérez", email })).toBe("Ana Pérez");
    expect(nameOf({ first_name: "Ana", last_name: null, email })).toBe("Ana");
    expect(nameOf({ first_name: null, last_name: "Pérez", email })).toBe("Pérez");
    expect(nameOf({ first_name: null, last_name: null, email })).toBe(email);
    expect(nameOf({ first_name: "", last_name: " ", email })).toBe(email);
  });
});
