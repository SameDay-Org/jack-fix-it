import "@/i18n";

import { screen } from "@testing-library/react-native";

import { apiGet, useSession } from "@/api";

import { HomeScreen } from "../HomeScreen";
import { CATEGORIES, renderWithQuery, signedIn } from "./helpers";

jest.mock("@/api", () => ({
  ...jest.requireActual("../../../api/errors"),
  onSignOut: jest.fn(),
  apiGet: jest.fn(),
  useSession: jest.fn(),
  logout: jest.fn(),
}));
jest.mock("expo-router", () => jest.requireActual("./helpers").homeRouterMock());
// "Your jobs" on the pro's home (#63) has its own suite (features/pro-jobs); stubbed here.
jest.mock("@/features/pro-jobs", () => ({
  YourJobs: () => null,
  useProJobs: () => ({ refetch: () => Promise.resolve() }),
}));
// "Finish your profile" (#36) has its own suite too (features/pro-profile); stubbed here as
// an approved pro's, so the home lists requests (the gate of #38 has its own suite).
jest.mock("@/features/pro-profile", () => ({
  ProfileChecklistCard: () => null,
  useMyProProfile: () => ({
    data: { verification_status: "approved", payouts_enabled: true },
    refetch: () => Promise.resolve(),
  }),
}));
// The wallet (#70) has its own suite (features/earnings); left out here.
jest.mock("@/features/earnings", () => ({
  EarningsCard: () => null,
  useRefreshEarningsTotals: () => () => Promise.resolve(),
}));
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

const NO_OPPORTUNITIES = { items: [], next_cursor: null };

describe("index route", () => {
  beforeEach(() =>
    jest
      .mocked(apiGet)
      .mockReset()
      .mockImplementation((async (path: string) =>
        path === "/v1/categories" ? CATEGORIES : NO_OPPORTUNITIES) as unknown as typeof apiGet),
  );

  it("customer gets the customer home", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role: "customer" }));

    await renderWithQuery(<HomeScreen />);

    expect(await screen.findByRole("button", { name: "Painting" })).toBeTruthy();
    expect(screen.getByTestId("customer-home")).toBeTruthy();
    expect(screen.queryByTestId("pro-home")).toBeNull();
    expect(screen.queryByTestId("home-screen")).toBeNull();
  });

  it("pro gets the pro home with the new opportunities", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role: "pro", first_name: "Dan" }));

    await renderWithQuery(<HomeScreen />);

    expect(screen.getByTestId("pro-home")).toBeTruthy();
    expect(screen.getByRole("header", { name: "Hi, Dan" })).toBeTruthy();
    expect(screen.getByRole("header", { name: "New opportunities" })).toBeTruthy();
    expect(await screen.findByText("No new requests right now")).toBeTruthy();
    expect(apiGet).toHaveBeenCalledWith(
      "/v1/pros/me/opportunities",
      expect.objectContaining({ auth: true }),
    );
    expect(screen.queryByTestId("customer-home")).toBeNull();
    expect(screen.queryByTestId("home-screen")).toBeNull();
  });

  it.each(["agent", "admin"] as const)("%s gets the placeholder", async (role) => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role }));

    await renderWithQuery(<HomeScreen />);

    expect(screen.getByTestId("home-screen")).toBeTruthy();
    expect(screen.queryByTestId("customer-home")).toBeNull();
    expect(screen.queryByTestId("pro-home")).toBeNull();
    expect(apiGet).not.toHaveBeenCalled();
  });
});
