import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react-native";
import { router } from "expo-router";
import type { ReactElement } from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { ApiError, apiPost, attachQueryClient, beforeSignOut, logout, NetworkError } from "@/api";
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
jest.mock("expo-status-bar", () => ({ StatusBar: () => null }));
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

const deleteButton = () => screen.getByRole("button", { name: "Delete account" });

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
    ["refund_pending", "A payment back to your card hasn't arrived yet. Try again once it has."],
    ["payment_in_progress", "A payment is still being made. Try again in a few minutes."],
    ["payout_pending", "A payout is still on its way. Try again once it has arrived."],
    [
      "active_quote",
      "You have a quote that is still open or being paid. Try again once it has closed.",
    ],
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
        screen.getByText(
          "Check again in a moment. If you're signed out, the deletion went through.",
        ),
      ).toBeOnTheScreen();
      expect(screen.queryByText(/Nothing was deleted|couldn't reach|didn't delete/)).toBeNull();
      expect(logout).not.toHaveBeenCalled();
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

describe("a deletion that returns 204", () => {
  it("clears the session, the secure store token, the push token, and the local data", async () => {
    // The real session, signed in on the device, the way a person has it before deleting.
    fetchMock.mockImplementation(async (...call) => {
      const path = callPath(call);
      if (path === "/v1/auth/login") return jsonResponse(200, { ...authResponse(1), user });
      if (path === "/v1/me/delete" || path === "/v1/auth/logout") return jsonResponse(204);
      throw new Error(`unexpected request to ${path}`);
    });
    const client = new QueryClient();
    attachQueryClient(client);
    client.setQueryData(["account", "addresses"], { items: [{ id: "a" }] });
    await actual.login({ email: user.email, password: PASSWORD });
    expect(sessionStore.getState().status).toBe("signedIn");
    expect(storedRefreshToken()).not.toBeNull();

    // Stands in for the push token's removal, which runs while the session can still call the API.
    const removePushToken = jest.fn(async () => {
      expect(sessionStore.getState().status).toBe("signedIn");
      expect(storedRefreshToken()).not.toBeNull();
    });
    const unregister = beforeSignOut(removePushToken, { timeoutMs: 1000 });
    jest.mocked(apiPost).mockImplementationOnce(actual.apiPost);
    jest.mocked(logout).mockImplementationOnce(actual.logout);

    try {
      await renderScreen(<DeleteAccountScreen />, client);
      await submitWith(PASSWORD);

      await waitFor(() => expect(sessionStore.getState().status).toBe("signedOut"));
      expect(callsTo(fetchMock, "/v1/me/delete")).toHaveLength(1);
      expect(removePushToken).toHaveBeenCalledTimes(1);
      expect(storedRefreshToken()).toBeNull();
      expect(secureStoreMock.deleteItemAsync).toHaveBeenCalled();
      expect(client.getQueryData(["account", "addresses"])).toBeUndefined();
      expect(showToast).toHaveBeenCalledWith({
        message: "Your account is deleted.",
        tone: "neutral",
      });
    } finally {
      unregister();
    }
  });
});

describe("AccountMenu", () => {
  it("opens the deletion screen from the foot of the Account tab", async () => {
    await renderScreen(<AccountMenu />);

    await fireEvent.press(screen.getByRole("button", { name: "Delete account" }));
    expect(router.push).toHaveBeenCalledWith("/account/delete");
  });
});
