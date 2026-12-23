import { render } from "@testing-library/react-native";

import RootLayout from "../../../app/_layout";

// The app's start (#768): a logout the app was killed in is finished by the restore, and that
// logout takes the push token off the account first, so the removal is armed before the restore.
// Once the restore has settled the session, what an account that left may hold comes off without
// a session (#769): a logout the restore finishes leaves its mark too.
const mockStart: string[] = [];
jest.mock("@/api", () => ({
  attachQueryClient: () => mockStart.push("attach the cache"),
  restoreSession: async () => {
    mockStart.push("restore");
    await Promise.resolve();
    mockStart.push("restore settled");
  },
}));
jest.mock("@/features/notifications/pushToken", () => ({
  armPushTokenRemoval: () => mockStart.push("arm the push removal"),
  releasePushTokensLeftBehind: async () => {
    mockStart.push("release what a logout left");
    return true;
  },
}));
jest.mock("@/features/notifications/listen", () => ({ listenForPushTaps: () => () => undefined }));
jest.mock("@/features/account", () => ({ AccountLanguage: () => null }));
jest.mock("@/features/launch", () => ({ LaunchShell: () => null }));
// The stylesheet NativeWind compiles at build time; Jest has no transform for it.
jest.mock("../../../global.css", () => ({}));
jest.mock("@/features/payments/sheetCustomer", () => ({}));
jest.mock("@/features/pro-jobs/sharing/sender", () => ({}));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

it("arms the push token's removal, restores the session, then releases what a logout left", async () => {
  await render(<RootLayout />);

  expect(mockStart).toEqual([
    "attach the cache",
    "arm the push removal",
    "restore",
    "restore settled",
    "release what a logout left",
  ]);
});
