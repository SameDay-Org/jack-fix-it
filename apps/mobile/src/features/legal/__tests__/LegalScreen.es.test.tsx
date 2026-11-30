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

describe("LegalScreen in Spanish", () => {
  it("shows the Spanish texts and opens the Spanish pages in Spanish", async () => {
    await i18n.changeLanguage("es");

    await renderScreen(<LegalScreen />);

    expect(
      screen.getByRole("header", { name: "Términos de servicio de John Got It" }),
    ).toBeOnTheScreen();
    await fireEvent.press(screen.getByTestId("legal-proAgreement-web"));
    expect(openURL).toHaveBeenCalledWith("https://johngotit.com/es/pro-agreement");
  });
});

describe("LegalConsent in Spanish", () => {
  it("adds the Pro Agreement for a pro, in Spanish with the Spanish pages", async () => {
    await i18n.changeLanguage("es");

    await renderScreen(<LegalConsent pro testID="consent" />);

    expect(screen.getByRole("link", { name: "Acuerdo para profesionales" })).toBeOnTheScreen();
    await fireEvent.press(screen.getByTestId("consent-terms"));
    expect(openURL).toHaveBeenCalledWith("https://johngotit.com/es/terms");
  });
});
