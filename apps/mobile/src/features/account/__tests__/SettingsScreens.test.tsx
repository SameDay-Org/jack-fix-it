import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { router } from "expo-router";
import { openBrowserAsync } from "expo-web-browser";
import type { ReactElement } from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { useSession } from "@/api";
import i18n from "@/i18n";

import { METRICS } from "../../auth/__tests__/helpers";
import { signedIn } from "../../home/__tests__/helpers";
import { LegalScreen } from "../InfoScreens";
import { refreshPermission, resetPermissionForTests } from "../../notifications/permission";
import { SettingsScreen } from "../SettingsScreen";

jest.mock("@/api", () => ({ useSession: jest.fn() }));
jest.mock("expo-router", () => ({
  router: { push: jest.fn(), back: jest.fn(), canGoBack: jest.fn(() => true), replace: jest.fn() },
}));
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock("expo-notifications");
// The root mock, the instance the Legal tests assert on (see __mocks__/expo-web-browser.ts).
jest.mock("expo-web-browser");
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

// Settings saves the language through a mutation (#218), so it renders under a Query cache.
const renderScreen = (ui: ReactElement) =>
  render(
    <SafeAreaProvider initialMetrics={METRICS}>
      <QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>
    </SafeAreaProvider>,
  );

beforeEach(() => {
  jest.mocked(router.push).mockClear();
  jest.mocked(router.back).mockClear();
  jest.mocked(router.replace).mockClear();
  jest.mocked(router.canGoBack).mockReturnValue(true);
});

afterEach(async () => {
  await i18n.changeLanguage("en");
});

describe("SettingsScreen", () => {
  it("lists the email and the verified phone, to their owner", async () => {
    jest
      .mocked(useSession)
      .mockReturnValue(signedIn({ phone: "+14155550123", phone_verified: true }));

    await renderScreen(<SettingsScreen />);

    expect(screen.getByRole("header", { name: "Settings" })).toBeOnTheScreen();
    expect(screen.getByTestId("settings-email")).toHaveTextContent("Emailmaria@example.com");
    expect(screen.getByTestId("settings-phone")).toHaveTextContent(
      "Phone+1 (415) 555-0123Verified",
    );
    expect(screen.queryByRole("button", { name: /Verify your phone/ })).toBeNull();
  });

  it("says whether notifications are on, under its own heading (#334)", async () => {
    resetPermissionForTests();
    jest.mocked(useSession).mockReturnValue(signedIn());
    await act(async () => {
      await refreshPermission();
    });

    await renderScreen(<SettingsScreen />);

    // The section's heading, then the row's label.
    expect(screen.getAllByText("Notifications", { exact: true })).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Notifications, Off" })).toBeOnTheScreen();
  });

  it("offers to verify an unverified phone", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn());

    await renderScreen(<SettingsScreen />);
    await fireEvent.press(
      screen.getByRole("button", { name: "Verify your phone, Not verified yet" }),
    );

    expect(router.push).toHaveBeenCalledWith("/verify-phone");
  });

  it("goes back, or to Account when opened with nothing behind it", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn());
    await renderScreen(<SettingsScreen />);

    await fireEvent.press(screen.getByRole("button", { name: "Back" }));
    expect(router.back).toHaveBeenCalledTimes(1);

    jest.mocked(router.canGoBack).mockReturnValue(false);
    await fireEvent.press(screen.getByRole("button", { name: "Back" }));
    expect(router.replace).toHaveBeenCalledWith("/account");
  });

  it("reads in Spanish", async () => {
    await i18n.changeLanguage("es");
    jest.mocked(useSession).mockReturnValue(signedIn());

    await renderScreen(<SettingsScreen />);

    expect(screen.getByRole("header", { name: "Configuración" })).toBeOnTheScreen();
    expect(screen.getByTestId("settings-email")).toHaveTextContent("Correomaria@example.com");
    expect(
      screen.getByRole("button", { name: "Verifica tu teléfono, Aún no verificado" }),
    ).toBeOnTheScreen();
  });
});

describe("LegalScreen", () => {
  const press = (name: string) => fireEvent.press(screen.getByRole("button", { name }));

  beforeEach(() => {
    jest.mocked(openBrowserAsync).mockClear();
  });

  it("a customer sees the Terms and the Privacy Policy, each opening its page", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role: "customer" }));

    await renderScreen(<LegalScreen />);

    expect(screen.getByRole("header", { name: "Legal" })).toBeOnTheScreen();
    expect(
      screen.getByText("The documents that apply to your account. Each one opens on our website."),
    ).toBeOnTheScreen();
    const buttons = screen.getAllByRole("button");
    expect(buttons.map((button) => button.props.accessibilityLabel)).toEqual([
      "Back",
      "Terms of Service",
      "Privacy Policy",
    ]);
    for (const button of buttons.slice(1)) {
      expect(button.props.accessibilityHint).toBe("Opens in the browser");
    }

    await press("Terms of Service");

    expect(openBrowserAsync).toHaveBeenCalledTimes(1);
    expect(openBrowserAsync).toHaveBeenCalledWith("https://johngotit.com/terms");
  });

  it("a pro also sees the Pro Agreement", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role: "pro" }));

    await renderScreen(<LegalScreen />);

    expect(screen.getAllByRole("button").map((button) => button.props.accessibilityLabel)).toEqual([
      "Back",
      "Terms of Service",
      "Privacy Policy",
      "Pro Agreement",
    ]);

    await press("Pro Agreement");

    expect(openBrowserAsync).toHaveBeenCalledWith("https://johngotit.com/pro-agreement");
  });

  it("reads in Spanish and opens the Spanish pages", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role: "customer" }));
    await i18n.changeLanguage("es");

    await renderScreen(<LegalScreen />);

    expect(screen.getByRole("header", { name: "Legal" })).toBeOnTheScreen();
    expect(screen.getByRole("button", { name: "Atrás" })).toBeOnTheScreen();
    expect(
      screen.getByRole("button", { name: "Términos de servicio" }).props.accessibilityHint,
    ).toBe("Se abre en el navegador");
    expect(screen.getByRole("button", { name: "Política de privacidad" })).toBeOnTheScreen();
    expect(screen.queryByRole("button", { name: "Acuerdo para profesionales" })).toBeNull();

    await press("Política de privacidad");

    expect(openBrowserAsync).toHaveBeenCalledWith("https://johngotit.com/es/privacy");
  });

  it("no line says the texts are still coming", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role: "pro" }));
    const coming = /published here|being finalized|publicaremos|terminando/;

    await renderScreen(<LegalScreen />);
    expect(screen.queryByText(coming)).toBeNull();

    await screen.unmount();
    await i18n.changeLanguage("es");
    await renderScreen(<LegalScreen />);
    expect(screen.getByRole("button", { name: "Acuerdo para profesionales" })).toBeOnTheScreen();
    expect(screen.queryByText(coming)).toBeNull();
  });
});
