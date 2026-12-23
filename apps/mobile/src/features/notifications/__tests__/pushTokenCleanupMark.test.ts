import { QueryClient } from "@tanstack/react-query";

import { apiDelete, apiPut } from "@/api";

import { attachQueryClient, login, logout, sessionStore } from "../../../api/session";
import {
  authResponse,
  installFetchMock,
  jsonResponse,
  resetSecureStore,
  user,
} from "../../../api/__tests__/helpers";
import { resetPermissionForTests } from "../permission";
import { resetPushTokenForTests, syncPushToken } from "../pushToken";

// #769: whether a call is the logout's cleanup (#757) is passed by each caller, not read from a
// flag the module sets while the removal runs. The push queue runs one operation at a time, so
// both behave the same today; these pin that each caller passes its own.
jest.mock("@/api", () => {
  const actual = jest.requireActual<typeof import("@/api")>("@/api");
  return { ...actual, apiPut: jest.fn(actual.apiPut), apiDelete: jest.fn(actual.apiDelete) };
});
jest.mock("expo-notifications");
jest.mock(
  "../../../api/config",
  () => jest.requireActual("../../../api/__tests__/helpers").configMock,
);
jest.mock(
  "expo-secure-store",
  () => jest.requireActual("../../../api/__tests__/helpers").secureStoreMock,
);
jest.mock("../config", () => ({
  notificationsConfig: { removalTimeoutMs: 3_000, projectId: "project-1" },
}));

const notifications =
  jest.requireMock<typeof import("../../../../__mocks__/expo-notifications")>("expo-notifications");

/** Each device call's `signOutCleanup`, in the order the calls were made. */
function cleanupMarks(): { method: string; cleanup: boolean | undefined }[] {
  const put = jest.mocked(apiPut).mock;
  const del = jest.mocked(apiDelete).mock;
  return [
    ...put.calls.map((call, i) => ({ at: put.invocationCallOrder[i] ?? 0, method: "PUT", call })),
    ...del.calls.map((call, i) => ({
      at: del.invocationCallOrder[i] ?? 0,
      method: "DELETE",
      call,
    })),
  ]
    .sort((a, b) => a.at - b.at)
    .map(({ method, call }) => ({ method, cleanup: call[2]?.signOutCleanup }));
}

beforeEach(async () => {
  notifications.resetNotificationsMock();
  notifications.getPermissionsAsync.mockImplementation(async () =>
    notifications.permission("granted"),
  );
  resetPermissionForTests();
  resetPushTokenForTests();
  resetSecureStore();
  const fetchMock = installFetchMock();
  fetchMock.mockImplementation(async (url) => {
    const path = new URL(url).pathname;
    if (path === "/v1/auth/login") return jsonResponse(200, authResponse(1));
    return jsonResponse(204);
  });
  attachQueryClient(new QueryClient());
  sessionStore.setState({ status: "signedOut", user: null, accessToken: null });
  await login({ email: user.email, password: "a-long-password" });
  jest.mocked(apiPut).mockClear();
  jest.mocked(apiDelete).mockClear();
});

describe("the logout's cleanup mark, passed by each caller (#769)", () => {
  it("a registration's calls never carry it; every call of the logout's removal does", async () => {
    await syncPushToken();
    const registration = cleanupMarks();
    await logout();

    expect(registration).toEqual([{ method: "PUT", cleanup: false }]);
    expect(cleanupMarks().slice(registration.length)).toEqual([
      { method: "DELETE", cleanup: true },
    ]);
  });

  it("the removal's own move of a token another PUT may still change is cleanup too", async () => {
    // A registration whose answer is lost leaves the token unanswered: the removal moves it here
    // first, then takes it off, and both calls are the logout's.
    jest.mocked(apiPut).mockRejectedValueOnce(new TypeError("Network request failed"));
    await syncPushToken();
    const registration = cleanupMarks();
    await logout();

    expect(registration).toEqual([{ method: "PUT", cleanup: false }]);
    expect(cleanupMarks().slice(registration.length)).toEqual([
      { method: "PUT", cleanup: true },
      { method: "DELETE", cleanup: true },
    ]);
  });
});
