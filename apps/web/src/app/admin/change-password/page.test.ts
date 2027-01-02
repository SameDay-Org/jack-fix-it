import { isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { bound, FakeCookieJar, MARKER, routeFetch, user } from "@/lib/test-helpers";

const { jar, changePassword } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  changePassword: vi.fn(),
}));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  // What src/proxy.ts tells the server about the request: the path that was asked for.
  headers: async () => new Headers({ "x-jfi-path": "/admin/change-password" }),
}));
vi.mock("next/navigation", async () => {
  const { RedirectSignal: Signal } = await import("@/lib/test-helpers");
  return {
    redirect: (url: string) => {
      throw new Signal(url);
    },
    unstable_rethrow: () => undefined,
  };
});

vi.mock("./actions", () => ({ changePassword }));

import { READER_COOKIE } from "@/lib/reader";
import { ACCESS_COOKIE, REFRESH_COOKIE, SESSION_COOKIE } from "@/lib/session";

import { DropKeptPages, KeptPages } from "../kept-pages";
import AdminLayout, { metadata as adminMetadata } from "../layout";
import { AMOUNT } from "./change";
import { ChangeForm, type ChangeFormText } from "./change-form";
import ChangePasswordPage, { generateMetadata } from "./page";

const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  cookies = new FakeCookieJar();
  jar.current = cookies;
  cookies.reset({
    [SESSION_COOKIE]: MARKER,
    [ACCESS_COOKIE]: bound("at-1"),
    [REFRESH_COOKIE]: bound("rt-1"),
  });
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
  changePassword.mockReset();
});

/** Who `/me` says is signed in: an agent with a temporary password unless told otherwise. */
function signedIn(extra: Parameters<typeof user>[1] = {}): void {
  const who = user("agent", { password_change_required: true, ...extra });
  fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => Response.json(who) }));
}

/** The first `type` element in a tree the server made. */
function find<P>(node: ReactNode, type: (props: P) => ReactNode): ReactElement<P> | null {
  for (const child of Array.isArray(node) ? node : [node]) {
    if (!isValidElement<{ children?: ReactNode }>(child)) continue;
    if (child.type === type) return child as unknown as ReactElement<P>;
    const inside = find(child.props.children, type);
    if (inside) return inside;
  }
  return null;
}

/** What the page hands to its form. */
async function handed() {
  return find(await ChangePasswordPage(), ChangeForm)!.props;
}

describe("the page where a temporary password is changed (#857)", () => {
  it("says why, for which account, and has a way out", async () => {
    signedIn();
    const html = renderToStaticMarkup(await ChangePasswordPage());

    expect(html).toMatch(/^<main lang="en"/);
    expect(html).toMatch(/<h1[^>]*>Choose your own password<\/h1>/);
    expect(html).toContain("You signed in with a temporary password. Choose your own to continue.");
    expect(html).toContain("Signed in as staff.probe@example.com");
    for (const label of ["Current password", "New password", "Repeat the new password"]) {
      expect(html).toContain(`>${label}</label>`);
    }
    expect(html).toContain("Save and continue");
    expect(html).toMatch(/<form(?:(?!<form).)*Log out/);
    // None of the panel, which is closed to this account: no link to anywhere.
    expect(html).not.toContain("<a ");
  });

  it("has no form that is a GET, and no press that does not wait for the script (#750)", async () => {
    signedIn();
    const html = renderToStaticMarkup(await ChangePasswordPage());

    // The change, whose method is its own, and the sign-out, whose action gives it a POST.
    const forms = html.match(/<form[^>]*>/g) ?? [];
    expect(forms).toHaveLength(2);
    expect(forms[0]).toContain('method="post"');
    expect(forms[1]).toContain('action="');
    expect(html).not.toMatch(/method="get"/i);
    // Save, Log out and the three that show a password.
    const buttons = html.match(/<button[^>]*>/g) ?? [];
    expect(buttons).toHaveLength(5);
    for (const button of buttons) expect(button).toContain('disabled=""');
  });

  it("speaks the account's language", async () => {
    signedIn({ locale: "es" });
    const html = renderToStaticMarkup(await ChangePasswordPage());

    expect(html).toMatch(/^<main lang="es"/);
    expect(html).toMatch(/<h1[^>]*>Elige tu propia contraseña<\/h1>/);
    expect(html).toContain("Sesión iniciada como staff.probe@example.com");
    expect(html).toContain("Guardar y continuar");
    expect(html).toContain("Cerrar sesión");
    expect(await generateMetadata()).toEqual({ title: "Elige tu propia contraseña · John Got It" });
  });

  it("is named in the tab, and stays out of every index as the rest of /admin", async () => {
    signedIn();
    // The title alone: the robots rule is the admin layout's, which nothing here replaces.
    expect(await generateMetadata()).toEqual({ title: "Choose your own password · John Got It" });
    expect(adminMetadata.robots).toEqual({ index: false, follow: false });
  });

  it("sends empty password fields: no value is ever written for the browser", async () => {
    signedIn();
    const html = renderToStaticMarkup(await ChangePasswordPage());
    const inputs = html.match(/<input[^>]*>/g) ?? [];
    const passwords = inputs.filter((input) => input.includes('type="password"'));

    expect(passwords).toHaveLength(3);
    for (const input of passwords) expect(input).not.toContain("value");
    // The one value there is: whose account it is.
    expect(inputs.filter((input) => input.includes("value="))).toEqual([
      expect.stringContaining('value="staff.probe@example.com"'),
    ]);
  });

  it("ties its change to the account it was drawn for", async () => {
    signedIn();
    const form = new FormData();
    await (await handed()).action(form);

    // Another account may sign in meanwhile, in another tab: the action asks for this one.
    expect(changePassword.mock.calls).toEqual([[user("agent").id, form]]);
  });

  it.each<["en" | "es", ChangeFormText]>([
    [
      "en",
      {
        fields: {
          current_password: { label: "Current password", show: "Show the current password" },
          new_password: { label: "New password", show: "Show the new password" },
          repeat_password: { label: "Repeat the new password", show: "Show the repeated password" },
        },
        submit: "Save and continue",
        submitting: "Saving…",
        errors: {
          current_missing: "Enter the current password.",
          new_missing: "Enter a new password.",
          mismatch: "The two new passwords are not the same.",
          wrong_or_expired:
            "The current password is wrong or has expired. If it expired, ask an admin for a new one.",
          same: "Choose a password other than the current one.",
          too_short: `Use at least ${AMOUNT} characters.`,
          too_long: `Use up to ${AMOUNT} characters.`,
          not_accepted:
            "One of these passwords is too short or too long. Check them and try again.",
          rate_limited_in: `Too many tries. Try again in ${AMOUNT}\u00a0min.`,
          rate_limited: "Too many tries. Try again later.",
          unavailable: "We couldn't save your password. Try again in a moment.",
          unconfirmed:
            "We couldn't confirm that your password was saved. Try again. If you have to sign in again, use the new password first.",
        },
      },
    ],
    [
      "es",
      {
        fields: {
          current_password: { label: "Contraseña actual", show: "Mostrar la contraseña actual" },
          new_password: { label: "Nueva contraseña", show: "Mostrar la nueva contraseña" },
          repeat_password: {
            label: "Repite la nueva contraseña",
            show: "Mostrar la contraseña repetida",
          },
        },
        submit: "Guardar y continuar",
        submitting: "Guardando…",
        errors: {
          current_missing: "Escribe la contraseña actual.",
          new_missing: "Escribe una contraseña nueva.",
          mismatch: "Las dos contraseñas nuevas no coinciden.",
          wrong_or_expired:
            "La contraseña actual es incorrecta o venció. Si venció, pide una nueva a un administrador.",
          same: "Elige una contraseña distinta de la actual.",
          too_short: `Usa al menos ${AMOUNT} caracteres.`,
          too_long: `Usa hasta ${AMOUNT} caracteres.`,
          not_accepted:
            "Una de estas contraseñas es demasiado corta o demasiado larga. Revísalas y vuelve a intentarlo.",
          rate_limited_in: `Demasiados intentos. Vuelve a intentarlo en ${AMOUNT}\u00a0min.`,
          rate_limited: "Demasiados intentos. Vuelve a intentarlo más tarde.",
          unavailable: "No pudimos guardar tu contraseña. Vuelve a intentarlo en un momento.",
          unconfirmed:
            "No pudimos confirmar que tu contraseña se guardó. Vuelve a intentarlo. Si tienes que ingresar de nuevo, usa primero la nueva contraseña.",
        },
      },
    ],
  ])("hands the form every word it says, with room for the numbers (%s)", async (locale, text) => {
    signedIn({ locale });

    expect((await handed()).text).toEqual(text);
  });

  it("is for a temporary password only: any other account goes to the panel", async () => {
    for (const said of [false, undefined]) {
      signedIn({ password_change_required: said });
      await expect(ChangePasswordPage()).rejects.toMatchObject({ url: "/admin" });
      await expect(generateMetadata()).rejects.toMatchObject({ url: "/admin" });
    }
  });

  it("without a session goes where the panel's pages go, and is no page to come back to", async () => {
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": () => Response.json({ error: { code: "invalid_token" } }, { status: 401 }),
      }),
    );
    await expect(ChangePasswordPage()).rejects.toMatchObject({ url: "/admin/session/refresh" });
    cookies.reset({});
    await expect(ChangePasswordPage()).rejects.toMatchObject({ url: "/admin/session/end" });
  });
});

describe("the pages that the router kept (#1017)", () => {
  it("are not shown again once the change of the password is asked for", async () => {
    signedIn();
    expect(find(await ChangePasswordPage(), DropKeptPages)).not.toBeNull();
  });

  it("go by the sign-in that the layout above every panel page is drawn for", async () => {
    for (const reader of ["a-random-value", undefined]) {
      cookies.reset(reader === undefined ? {} : { [READER_COOKIE]: reader });
      const rule = find(await AdminLayout({ children: null }), KeptPages);
      expect(rule?.props.reader).toBe(reader ?? null);
    }
  });
});
