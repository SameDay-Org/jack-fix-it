import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { router } from "expo-router";
import type { ReactElement } from "react";
import { Linking } from "react-native";
import { SafeAreaProvider } from "react-native-safe-area-context";

import i18n from "@/i18n";

import { METRICS } from "../../auth/__tests__/helpers";
import { LegalConsent } from "../LegalConsent";
import { LegalScreen } from "../LegalScreen";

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

let openURL: jest.SpyInstance;

beforeEach(async () => {
  await i18n.changeLanguage("en");
  jest.mocked(router.back).mockClear();
  jest.mocked(router.canGoBack).mockReturnValue(true);
  openURL = jest.spyOn(Linking, "openURL").mockResolvedValue(undefined);
});

afterEach(() => {
  openURL.mockRestore();
});

describe("LegalScreen", () => {
  it("shows the three documents' links first, then the Terms in English", async () => {
    await renderScreen(<LegalScreen />);

    expect(screen.getByRole("header", { name: "Legal" })).toBeOnTheScreen();
    expect(
      screen.getByRole("link", { name: "Terms of Service: Read on the web" }),
    ).toBeOnTheScreen();
    expect(screen.getByRole("link", { name: "Privacy Policy: Read on the web" })).toBeOnTheScreen();
    expect(screen.getByRole("link", { name: "Pro Agreement: Read on the web" })).toBeOnTheScreen();
    expect(screen.getByRole("header", { name: "John Got It Terms of Service" })).toBeOnTheScreen();
  });

  it("opens each document's public page in English", async () => {
    await renderScreen(<LegalScreen />);

    await fireEvent.press(screen.getByTestId("legal-terms-web"));
    await fireEvent.press(screen.getByTestId("legal-privacy-web"));
    await fireEvent.press(screen.getByTestId("legal-proAgreement-web"));
    expect(openURL.mock.calls.map(([url]) => url)).toEqual([
      "https://johngotit.com/terms",
      "https://johngotit.com/privacy",
      "https://johngotit.com/pro-agreement",
    ]);
  });

  it("goes back to the account with Back", async () => {
    await renderScreen(<LegalScreen />);

    await fireEvent.press(screen.getByRole("button", { name: "Back" }));
    expect(router.back).toHaveBeenCalled();
  });
});

describe("LegalConsent", () => {
  it("links the Terms and the Privacy Policy for a customer", async () => {
    await renderScreen(<LegalConsent pro={false} testID="consent" />);

    expect(screen.getByText("By creating an account, you agree to our:")).toBeOnTheScreen();
    expect(screen.getByRole("link", { name: "Terms of Service" })).toBeOnTheScreen();
    expect(screen.getByRole("link", { name: "Privacy Policy" })).toBeOnTheScreen();
    expect(screen.queryByRole("link", { name: "Pro Agreement" })).toBeNull();
  });
});
