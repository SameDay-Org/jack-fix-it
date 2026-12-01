import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { router } from "expo-router";
import type { ReactElement } from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { ApiError, apiPost, logout, NetworkError } from "@/api";
import { showToast } from "@/components/ui";
import i18n from "@/i18n";

import { METRICS } from "../../auth/__tests__/helpers";
import { AccountMenu } from "../AccountMenu";
import { DeleteAccountScreen } from "../DeleteAccountScreen";

jest.mock(
  "../../../api/config",
  () => jest.requireActual("../../../api/__tests__/helpers").configMock,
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

const renderScreen = (ui: ReactElement) =>
  render(
    <SafeAreaProvider initialMetrics={METRICS}>
      <QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>
    </SafeAreaProvider>,
  );

const deleteButton = () => screen.getByRole("button", { name: "Delete account" });

beforeEach(async () => {
  await i18n.changeLanguage("en");
  jest.clearAllMocks();
  jest.mocked(logout).mockResolvedValue(undefined);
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
    expect(screen.getByText(/They show as "Deleted user"\./)).toBeOnTheScreen();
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

    await fireEvent.changeText(screen.getByTestId("delete-password"), "correct horse");
    await fireEvent.press(deleteButton());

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

    await fireEvent.changeText(screen.getByTestId("delete-password"), "wrong");
    await fireEvent.press(deleteButton());

    expect(await screen.findByText("That password isn't right.")).toBeOnTheScreen();
    expect(logout).not.toHaveBeenCalled();
  });

  it("says why a 409 refuses the deletion, without the code", async () => {
    jest.mocked(apiPost).mockRejectedValue(new ApiError(409, "payout_pending"));
    await renderScreen(<DeleteAccountScreen />);

    await fireEvent.changeText(screen.getByTestId("delete-password"), "correct horse");
    await fireEvent.press(deleteButton());

    expect(await screen.findByText("Your account can't be deleted yet")).toBeOnTheScreen();
    expect(
      screen.getByText("A payout is still on its way. Try again once it has arrived."),
    ).toBeOnTheScreen();
    expect(screen.queryByText(/payout_pending/)).toBeNull();
    expect(logout).not.toHaveBeenCalled();
  });

  it("asks to try again when the network fails, and changes nothing", async () => {
    jest.mocked(apiPost).mockRejectedValue(new NetworkError(false));
    await renderScreen(<DeleteAccountScreen />);

    await fireEvent.changeText(screen.getByTestId("delete-password"), "correct horse");
    await fireEvent.press(deleteButton());

    expect(await screen.findByText("We couldn't reach John Got It")).toBeOnTheScreen();
    expect(
      screen.getByText("Check your connection and try again. Nothing was deleted."),
    ).toBeOnTheScreen();
    expect(logout).not.toHaveBeenCalled();
  });

  it("goes back when Cancel is pressed", async () => {
    await renderScreen(<DeleteAccountScreen />);

    await fireEvent.press(screen.getByRole("button", { name: "Cancel" }));
    expect(router.back).toHaveBeenCalled();
    expect(apiPost).not.toHaveBeenCalled();
  });
});

describe("AccountMenu", () => {
  it("opens the deletion screen from the foot of the Account tab", async () => {
    await renderScreen(<AccountMenu />);

    await fireEvent.press(screen.getByRole("button", { name: "Delete account" }));
    expect(router.push).toHaveBeenCalledWith("/account/delete");
  });
});
