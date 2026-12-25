import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react-native";
import { router } from "expo-router";
import type { ReactElement } from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";

import {
  ApiError,
  apiPost,
  attachQueryClient,
  beforeSignOut,
  logout,
  NetworkError,
  SessionExpiredError,
  sessionGeneration,
} from "@/api";
import { showToast } from "@/components/ui";
import i18n from "@/i18n";

import {
  authResponse,
  callPath,
  callsTo,
  installFetchMock,
  jsonResponse,
  resetSecureStore,
  secureStoreMock,
  storedRefreshToken,
  user,
  type FetchMock,
} from "../../../api/__tests__/helpers";
import { sessionStore } from "../../../api/session";
import { METRICS } from "../../auth/__tests__/helpers";
import { AccountMenu } from "../AccountMenu";
import { DeleteAccountScreen } from "../DeleteAccountScreen";

jest.mock(
  "../../../api/config",
  () => jest.requireActual("../../../api/__tests__/helpers").configMock,
);
jest.mock(
  "expo-secure-store",
  () => jest.requireActual("../../../api/__tests__/helpers").secureStoreMock,
);
jest.mock("@/api", () => ({
  ...jest.requireActual("@/api"),
  apiPost: jest.fn(),
  logout: jest.fn(),
}));
jest.mock("@/components/ui/toast", () => ({
  ...jest.requireActual("@/components/ui/toast"),
  showToast: jest.fn(),
}));
jest.mock("expo-router", () => ({
  router: { push: jest.fn(), back: jest.fn(), canGoBack: jest.fn(() => true), replace: jest.fn() },
}));
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

const PASSWORD = "correct horse battery";
const actual = jest.requireActual("@/api");

const renderScreen = (ui: ReactElement, client = new QueryClient()) =>
  render(
    <SafeAreaProvider initialMetrics={METRICS}>
      <QueryClientProvider client={client}>{ui}</QueryClientProvider>
    </SafeAreaProvider>,
  );

const deleteButton = () => screen.getByRole("button", { name: i18n.t("account.delete.confirm") });

/** Types the password and presses Delete, the way a customer does. */
async function submitWith(password: string) {
  await fireEvent.changeText(screen.getByTestId("delete-password"), password);
  await fireEvent.press(deleteButton());
}

let fetchMock: FetchMock;

beforeEach(async () => {
  await i18n.changeLanguage("en");
  jest.clearAllMocks();
  jest.mocked(logout).mockResolvedValue(undefined);
  resetSecureStore();
  fetchMock = installFetchMock();
});

describe("DeleteAccountScreen", () => {
  it("says what is deleted and what stays, and asks for the password", async () => {
    await renderScreen(<DeleteAccountScreen />);

    expect(screen.getByRole("header", { name: "Delete your account" })).toBeOnTheScreen();
    expect(
      screen.getByText(
        "Your name, email, phone number, addresses, photos, documents, devices and saved cards.",
      ),
    ).toBeOnTheScreen();
    expect(
      screen.getByText(/the photos from jobs and disputes, for the other side and for tax/),
    ).toBeOnTheScreen();
    expect(screen.getByLabelText("Current password")).toBeOnTheScreen();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeOnTheScreen();
    expect(deleteButton()).toBeOnTheScreen();
  });

  it("asks for the password before it sends anything", async () => {
    await renderScreen(<DeleteAccountScreen />);

    await fireEvent.press(deleteButton());
    expect(screen.getByText("Enter your current password.")).toBeOnTheScreen();
    expect(apiPost).not.toHaveBeenCalled();
  });

  it("sends the password to the deletion endpoint, then ends the session with a confirmation", async () => {
    jest.mocked(apiPost).mockResolvedValue(undefined);
    await renderScreen(<DeleteAccountScreen />);

    await submitWith("correct horse");

    expect(apiPost).toHaveBeenCalledWith(
      "/v1/me/delete",
      { password: "correct horse" },
      expect.objectContaining({ auth: true }),
    );
    expect(showToast).toHaveBeenCalledWith({
      message: "Your account is deleted.",
      tone: "neutral",
    });
    expect(logout).toHaveBeenCalledTimes(1);
  });

  it("shows a wrong password on the field and deletes nothing", async () => {
    jest.mocked(apiPost).mockRejectedValue(new ApiError(403, "invalid_password"));
    await renderScreen(<DeleteAccountScreen />);

    await submitWith("wrong");

    expect(await screen.findByText("That password isn't right.")).toBeOnTheScreen();
    expect(logout).not.toHaveBeenCalled();
  });

  it.each([
    [
      "active_job",
      "You have a job in progress, waiting for confirmation or for its payout. Finish it, then try again.",
    ],
    ["open_dispute", "A dispute is still open. Once it is settled, you can delete your account."],
    ["refund_pending", "A payment we're sending back to you hasn't closed yet. Try again later."],
    ["payment_in_progress", "One of your payments hasn't closed yet. Try again later."],
    ["payout_pending", "A payout or a tip for you hasn't closed yet. Try again later."],
    ["active_quote", "You have a quote that hasn't closed yet. Try again once it has."],
  ])(
    "explains the 409 %s in words, never the code, and deletes nothing",
    async (code, sentence) => {
      jest.mocked(apiPost).mockRejectedValue(new ApiError(409, code));
      await renderScreen(<DeleteAccountScreen />);

      await submitWith(PASSWORD);

      expect(await screen.findByText("Your account can't be deleted yet")).toBeOnTheScreen();
      expect(screen.getByText(sentence)).toBeOnTheScreen();
      expect(screen.queryByText(new RegExp(code))).toBeNull();
      expect(logout).not.toHaveBeenCalled();
    },
  );

  it("does not invent a reason for a 409 code it does not know", async () => {
    jest.mocked(apiPost).mockRejectedValue(new ApiError(409, "something_new"));
    await renderScreen(<DeleteAccountScreen />);

    await submitWith(PASSWORD);

    expect(await screen.findByText("We couldn't confirm the result")).toBeOnTheScreen();
    expect(logout).not.toHaveBeenCalled();
  });

  it("asks to try again when the rate limit refuses, and changes nothing", async () => {
    jest.mocked(apiPost).mockRejectedValue(new ApiError(429, "rate_limited"));
    await renderScreen(<DeleteAccountScreen />);

    await submitWith(PASSWORD);

    expect(await screen.findByText("Too many tries")).toBeOnTheScreen();
    expect(logout).not.toHaveBeenCalled();
  });

  it.each([
    ["no answer", new NetworkError(false)],
    ["a timeout", new NetworkError(true)],
    ["a server error", new ApiError(500, "internal_error")],
  ])(
    "shows a neutral 'could not confirm' on %s, without claiming it survived",
    async (_name, error) => {
      jest.mocked(apiPost).mockRejectedValue(error);
      await renderScreen(<DeleteAccountScreen />);

      await submitWith(PASSWORD);

      expect(await screen.findByText("We couldn't confirm the result")).toBeOnTheScreen();
      expect(
        screen.getByText("Check again in a moment, or email support if you're not sure."),
      ).toBeOnTheScreen();
      expect(screen.queryByText(/Nothing was deleted|couldn't reach|didn't delete/)).toBeNull();
      expect(logout).not.toHaveBeenCalled();
    },
  );

  it.each([
    ["a wrong password", new ApiError(403, "invalid_password")],
    ["a 409", new ApiError(409, "active_job")],
    ["a 429", new ApiError(429, "rate_limited")],
    ["a network failure", new NetworkError(false)],
  ])(
    "empties the password field after %s, and a retry needs it typed again",
    async (_name, error) => {
      jest.mocked(apiPost).mockRejectedValue(error);
      await renderScreen(<DeleteAccountScreen />);

      await submitWith(PASSWORD);

      await waitFor(() => expect(screen.getByTestId("delete-password")).toHaveDisplayValue(""));
      // Pressing Delete with the field empty sends nothing: the password must be typed again.
      await fireEvent.press(deleteButton());
      expect(apiPost).toHaveBeenCalledTimes(1);
    },
  );

  it("sends one request while one is in flight, from the button or from Return", async () => {
    let answer: () => void = () => undefined;
    jest.mocked(apiPost).mockReturnValue(
      new Promise<never>((resolve) => {
        answer = () => resolve(undefined as never);
      }),
    );
    await renderScreen(<DeleteAccountScreen />);

    await fireEvent.changeText(screen.getByTestId("delete-password"), PASSWORD);
    const button = deleteButton();
    await fireEvent.press(button);
    await fireEvent.press(button);
    fireEvent(screen.getByTestId("delete-password"), "submitEditing");
    expect(apiPost).toHaveBeenCalledTimes(1);

    answer();
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  });

  it("goes back when Cancel is pressed", async () => {
    await renderScreen(<DeleteAccountScreen />);

    await fireEvent.press(screen.getByRole("button", { name: "Cancel" }));
    expect(router.back).toHaveBeenCalled();
    expect(apiPost).not.toHaveBeenCalled();
  });
});

const invalidToken = () =>
  jsonResponse(401, { error: { code: "invalid_token", message: "Invalid token." } });

/**
 * A signed-in session (the real one), then the deletion answers 204 and the logout call gets
 * `logoutStatus`: 204 for a revoke that works, 401 when the server already revoked the session.
 * With `pushToken: "refused"`, the push token's removal (a sign-out task, run while the session can
 * still call the API) gets 401 and so does the refresh: the session ends inside that task, the
 * logout must still settle, and everything is cleared.
 */
async function deleteWithSession(
  logoutStatus: 204 | 401,
  pushToken: "accepted" | "refused" = "accepted",
) {
  const refused = pushToken === "refused";
  fetchMock.mockImplementation(async (...call) => {
    const path = callPath(call);
    if (path === "/v1/auth/login") return jsonResponse(200, { ...authResponse(1), user });
    if (path === "/v1/me/delete") return jsonResponse(204);
    if (refused && (path === "/v1/devices" || path === "/v1/auth/refresh")) return invalidToken();
    if (path === "/v1/auth/logout")
      return logoutStatus === 204 ? jsonResponse(204) : invalidToken();
    throw new Error(`unexpected request to ${path}`);
  });
  const client = new QueryClient();
  attachQueryClient(client);
  client.setQueryData(["account", "addresses"], { items: [{ id: "a" }] });
  await actual.login({ email: user.email, password: PASSWORD });
  expect(sessionStore.getState().status).toBe("signedIn");
  expect(storedRefreshToken()).not.toBeNull();

  // Stands in for the push token's removal, which runs while the session can still call the API.
  // A refused removal is recorded, not asserted here: the logout catches a failing task.
  const seen = { before: -1, after: -1, removal: undefined as unknown };
  const removePushToken = jest.fn(async () => {
    if (!refused) {
      expect(sessionStore.getState().status).toBe("signedIn");
      expect(storedRefreshToken()).not.toBeNull();
      return;
    }
    seen.before = sessionGeneration();
    seen.removal = await actual
      .apiDelete(
        "/v1/devices",
        { expo_push_token: "ExponentPushToken[device]" },
        // Marked as the logout's own cleanup, as the real removal's calls are (#757).
        { auth: true, generation: seen.before, signOutCleanup: true },
      )
      .catch((error: unknown) => error);
    seen.after = sessionGeneration();
  });
  const unregister = beforeSignOut(removePushToken, { timeoutMs: 1000 });
  jest.mocked(apiPost).mockImplementationOnce(actual.apiPost);
  let logoutDone: Promise<void> = Promise.resolve();
  jest.mocked(logout).mockImplementationOnce(() => (logoutDone = actual.logout()));

  try {
    await renderScreen(<DeleteAccountScreen />, client);
    await submitWith(PASSWORD);

    // The logout itself settles, so the cleanup is not left waiting on anything.
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    await expect(logoutDone).resolves.toBeUndefined();
    expect(sessionStore.getState().status).toBe("signedOut");
    expect(callsTo(fetchMock, "/v1/me/delete")).toHaveLength(1);
    expect(removePushToken).toHaveBeenCalledTimes(1);
    expect(storedRefreshToken()).toBeNull();
    expect(secureStoreMock.deleteItemAsync).toHaveBeenCalled();
    expect(client.getQueryData(["account", "addresses"])).toBeUndefined();
    expect(showToast).toHaveBeenCalledWith({
      message: "Your account is deleted.",
      tone: "neutral",
    });
    if (refused) {
      expect(seen.removal).toBeInstanceOf(SessionExpiredError);
      expect(seen.after).not.toBe(seen.before);
      expect(callsTo(fetchMock, "/v1/devices")).toHaveLength(1);
      expect(callsTo(fetchMock, "/v1/auth/refresh")).toHaveLength(1);
      expect(callsTo(fetchMock, "/v1/auth/logout")).toHaveLength(0);
    }
  } finally {
    unregister();
  }
}

describe("a deletion that returns 204", () => {
  it("clears the session, the secure store token, the push token, and the local data", async () => {
    await deleteWithSession(204);
  });

  it("still clears all of it when the server had already revoked the session (logout refused)", async () => {
    await deleteWithSession(401);
    expect(callsTo(fetchMock, "/v1/auth/logout")).toHaveLength(1);
  });

  it("still settles and clears all of it when the push token's removal and the refresh are refused", async () => {
    await deleteWithSession(204, "refused");
  });
});

describe("DeleteAccountScreen in Spanish", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("es");
  });

  afterEach(async () => {
    await i18n.changeLanguage("en");
  });

  it.each([
    [
      "active_job",
      "Tienes un trabajo en curso, esperando confirmación o su pago. Termínalo e inténtalo de nuevo.",
    ],
    ["open_dispute", "Hay una disputa abierta. Cuando se resuelva, podrás eliminar tu cuenta."],
    [
      "refund_pending",
      "Un pago que te enviamos de vuelta aún no se ha cerrado. Inténtalo más tarde.",
    ],
    ["payment_in_progress", "Uno de tus pagos aún no se ha cerrado. Inténtalo más tarde."],
    ["payout_pending", "Un cobro o una propina para ti aún no se ha cerrado. Inténtalo más tarde."],
    ["active_quote", "Tienes un presupuesto que aún no se ha cerrado. Inténtalo cuando se cierre."],
  ])(
    "explains the 409 %s in Spanish, never the code, and deletes nothing",
    async (code, sentence) => {
      jest.mocked(apiPost).mockRejectedValue(new ApiError(409, code));
      await renderScreen(<DeleteAccountScreen />);

      await submitWith(PASSWORD);

      expect(await screen.findByText("Tu cuenta aún no se puede eliminar")).toBeOnTheScreen();
      expect(screen.getByText(sentence)).toBeOnTheScreen();
      expect(screen.queryByText(new RegExp(code))).toBeNull();
      expect(logout).not.toHaveBeenCalled();
    },
  );

  it("shows the wrong password in Spanish on the field", async () => {
    jest.mocked(apiPost).mockRejectedValue(new ApiError(403, "invalid_password"));
    await renderScreen(<DeleteAccountScreen />);

    await submitWith("wrong");

    expect(await screen.findByText("La contraseña no es correcta.")).toBeOnTheScreen();
    expect(logout).not.toHaveBeenCalled();
  });

  it("says in Spanish that the result could not be confirmed, without claiming a result", async () => {
    jest.mocked(apiPost).mockRejectedValue(new NetworkError(false));
    await renderScreen(<DeleteAccountScreen />);

    await submitWith(PASSWORD);

    expect(await screen.findByText("No pudimos confirmar el resultado")).toBeOnTheScreen();
    expect(
      screen.getByText("Revisa de nuevo en un momento, o escribe a soporte si no estás seguro."),
    ).toBeOnTheScreen();
    expect(logout).not.toHaveBeenCalled();
  });
});

describe("AccountMenu", () => {
  it("opens the deletion screen from the foot of the Account tab", async () => {
    await renderScreen(<AccountMenu />);

    await fireEvent.press(screen.getByRole("button", { name: "Delete account" }));
    expect(router.push).toHaveBeenCalledWith("/account/delete");
  });
});
