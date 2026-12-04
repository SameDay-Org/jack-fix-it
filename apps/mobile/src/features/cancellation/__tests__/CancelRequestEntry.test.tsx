import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";
import { router } from "expo-router";
import type { ReactNode } from "react";
import { Alert, type AlertButton } from "react-native";

import i18n from "@/i18n";
import { ApiError, NetworkError, SessionExpiredError } from "@/api";
import { toastStore } from "@/components/ui/toast";

import {
  callPath,
  deferred,
  errorResponse,
  installFetchMock,
  jsonResponse,
  resetSecureStore,
  settle,
  user,
  type FetchMock,
} from "../../../api/__tests__/helpers";
import { attachQueryClient, sessionStore } from "../../../api/session";
import { SIGNED_OUT } from "../../auth/__tests__/helpers";
import { myRequestQueryKey } from "../../quotes/useMyRequest";
import { created } from "../../request/__tests__/helpers";
import { mayCancelRequest, requestCancelFailureOf, type RequestStatus } from "../api";
import { CancelRequestEntry } from "../CancelRequestEntry";

jest.mock(
  "../../../api/config",
  () => jest.requireActual("../../../api/__tests__/helpers").configMock,
);
jest.mock(
  "expo-secure-store",
  () => jest.requireActual("../../../api/__tests__/helpers").secureStoreMock,
);
jest.mock("expo-router", () => ({
  router: { back: jest.fn(), canGoBack: jest.fn(() => true), dismissTo: jest.fn() },
}));

const REQUEST = created();
const DETAIL_PATH = `/v1/requests/${REQUEST.id}`;
const CANCEL_PATH = `/v1/requests/${REQUEST.id}/cancel`;
const CANCELLED = {
  request_id: REQUEST.id,
  public_code: REQUEST.public_code,
  request_status: "cancelled",
  customer_status: "cancelled",
};
const CANCELLABLE: RequestStatus[] = ["received", "reviewing", "finding_pro", "quote_ready"];
const CLOSED: RequestStatus[] = ["accepted", "expired", "cancelled"];

let fetchMock: FetchMock;
let client: QueryClient;
let status: RequestStatus;
let posts: ReturnType<typeof deferred<Response>>[];
let alert: jest.SpyInstance;

const calls = (path: string) => fetchMock.mock.calls.filter((call) => callPath(call) === path);
const toast = () => toastStore.getState().current;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

/** Renders the entry once the request is read: its answer, not a tick count, decides the wait. */
async function renderEntry() {
  await render(<CancelRequestEntry requestId={REQUEST.id} />, { wrapper });
  await waitFor(() =>
    expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.status).toBe("success"),
  );
  await act(settle);
}

/** Taps the entry and answers the confirmation with the button named `label`. */
async function tapAndAnswer(label: string) {
  await fireEvent.press(await screen.findByTestId("request-cancel"));
  expect(alert).toHaveBeenCalledTimes(1);
  const buttons = alert.mock.calls[0][2] as AlertButton[];
  const button = buttons.find((b) => b.text === label);
  expect(button).toBeDefined();
  await act(async () => button?.onPress?.());
  await act(settle);
}

/** The API answers the cancel the entry sent; what it reads again lands before the test goes on. */
async function answerCancel(response: Response) {
  await waitFor(() => expect(posts).toHaveLength(1));
  await act(async () => {
    posts[0]?.resolve(response);
    await settle();
  });
  await waitFor(() => expect(client.isFetching()).toBe(0));
  await act(settle);
}

beforeEach(async () => {
  status = "received";
  posts = [];
  alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  jest.mocked(router.back).mockClear();
  jest.mocked(router.dismissTo).mockClear();
  jest.mocked(router.canGoBack).mockReturnValue(true);
  toastStore.setState({ current: null });
  fetchMock = installFetchMock();
  fetchMock.mockImplementation(async (...call) => {
    const path = callPath(call);
    if (path === DETAIL_PATH) return jsonResponse(200, created({ status }));
    if (path === CANCEL_PATH) {
      const post = deferred<Response>();
      posts.push(post);
      return post.promise;
    }
    return errorResponse(404, "not_found");
  });
  resetSecureStore();
  client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity, retry: false } } });
  attachQueryClient(client);
  await i18n.changeLanguage("en");
  sessionStore.setState({
    ...SIGNED_OUT,
    status: "signedIn",
    user,
    accessToken: "access-1",
    accessTokenExpiresAt: Date.now() + 900_000,
  });
});

afterEach(async () => {
  // A cancel still waiting for its answer ends inside act, as does what it reads again.
  await act(async () => {
    posts.forEach((post) => post.resolve(errorResponse(500, "internal_error")));
    await settle();
  });
  alert.mockRestore();
  await i18n.changeLanguage("en");
});

describe("Cancel request on the request's screen (item 1, #652)", () => {
  it.each(CANCELLABLE)(
    "is offered while the request is %s, before any quote is accepted",
    async (s) => {
      status = s;
      await renderEntry();
      expect(await screen.findByTestId("request-cancel")).toHaveTextContent("Cancel request");
    },
  );

  it.each(CLOSED)(
    "is left out once the request is %s: the job's own cancel takes over",
    async (s) => {
      status = s;
      await renderEntry();
      expect(screen.queryByTestId("request-cancel")).toBeNull();
    },
  );

  it("asks first, says it is free, and cancels once on confirm", async () => {
    await renderEntry();
    await tapAndAnswer("Cancel request");
    await answerCancel(jsonResponse(200, CANCELLED));
    expect(alert.mock.calls[0][0]).toBe("Cancel this request?");
    expect(alert.mock.calls[0][1]).toMatch(/^It's free: nothing was charged\./);
    expect(calls(CANCEL_PATH)).toHaveLength(1);
    expect(calls(CANCEL_PATH)[0][1]?.method).toBe("POST");
    expect(toast()).toMatchObject({ message: "Your request was cancelled.", tone: "success" });
    expect(router.back).toHaveBeenCalledTimes(1);
  });

  it("goes home after the cancel when there is nothing to go back to (a push opened it)", async () => {
    jest.mocked(router.canGoBack).mockReturnValue(false);
    await renderEntry();
    await tapAndAnswer("Cancel request");
    await answerCancel(jsonResponse(200, CANCELLED));
    expect(router.dismissTo).toHaveBeenCalledWith("/");
  });

  it("keeps the request when the customer says so: nothing is sent", async () => {
    await renderEntry();
    await tapAndAnswer("Keep it");
    expect(calls(CANCEL_PATH)).toHaveLength(0);
    expect(router.back).not.toHaveBeenCalled();
  });

  it("a request the API will not cancel any more (a quote was accepted) says so and is read again", async () => {
    await renderEntry();
    const reads = calls(DETAIL_PATH).length;
    status = "accepted";
    await tapAndAnswer("Cancel request");
    await answerCancel(errorResponse(409, "cancel_not_allowed"));
    expect(toast()).toMatchObject({
      message: "This request can't be cancelled anymore. What you see now is up to date.",
      tone: "danger",
    });
    await waitFor(() => expect(calls(DETAIL_PATH).length).toBeGreaterThan(reads));
    await waitFor(() => expect(screen.queryByTestId("request-cancel")).toBeNull());
    expect(router.back).not.toHaveBeenCalled();
  });

  it("speaks Spanish", async () => {
    await i18n.changeLanguage("es");
    await renderEntry();
    const entry = await screen.findByTestId("request-cancel");
    expect(entry).toHaveTextContent("Cancelar solicitud");
    await fireEvent.press(entry);
    expect(alert.mock.calls[0][0]).toBe("¿Cancelar esta solicitud?");
    expect(alert.mock.calls[0][1]).toMatch(/^Es gratis/);
  });
});

describe("the request cancel's API helpers", () => {
  it("lets the customer cancel only before a quote is accepted, as the API does", () => {
    for (const s of CANCELLABLE) expect(mayCancelRequest(s)).toBe(true);
    for (const s of CLOSED) expect(mayCancelRequest(s)).toBe(false);
  });

  it("maps every failure to the toast's own words", () => {
    expect(requestCancelFailureOf(new SessionExpiredError())).toBeNull();
    expect(requestCancelFailureOf(new NetworkError(false))).toBe("offline");
    expect(requestCancelFailureOf(new ApiError(429, "rate_limited"))).toBe("rateLimited");
    expect(requestCancelFailureOf(new ApiError(409, "cancel_not_allowed"))).toBe("closed");
    expect(requestCancelFailureOf(new ApiError(404, "not_found"))).toBe("closed");
    expect(requestCancelFailureOf(new ApiError(500, "internal_error"))).toBe("failed");
  });
});
