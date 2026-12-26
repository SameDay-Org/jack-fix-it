import "@/i18n";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react-native";
import type { ReactNode } from "react";

import type { QuoteCreate } from "@/features/opportunities/quoteDraft";
import { useSendQuote } from "@/features/opportunities/useSendQuote";
import { useAcceptQuote } from "@/features/quotes/useAcceptQuote";
import { useSendRequest } from "@/features/request/api";
import { resetDraft } from "@/features/request/requestDraft";
import type { RequestCreate } from "@/features/request/send";

import { SIGNED_OUT } from "../../features/auth/__tests__/helpers";
import { PAINTING } from "../../features/request/__tests__/helpers";
import { attachQueryClient, login, logout, sessionStore } from "../session";
import {
  authResponse,
  callPath,
  deferred,
  errorResponse,
  installFetchMock,
  jsonResponse,
  resetSecureStore,
  user,
  type FetchMock,
} from "./helpers";

jest.mock("../config", () => jest.requireActual("./helpers").configMock);
jest.mock("expo-secure-store", () => jest.requireActual("./helpers").secureStoreMock);

/**
 * #401: a mutation captures what it sends when the person acts. If something holds it before its
 * call goes out (an asynchronous `onMutate`, here the MutationCache's), the session may change
 * meanwhile. Each of these is pinned to the session the person acted in, so it is refused before
 * anything is sent: one account's body, key or action never goes out under another's token.
 */

const REQUEST_ID = "20000000-0000-4000-8000-000000000001";
const QUOTE_ID = "30000000-0000-4000-8000-000000000001";
const DISPATCH_ID = "40000000-0000-4000-8000-000000000001";
const OTHER = { ...user, id: "22222222-2222-4222-8222-222222222222" };

const REQUEST: RequestCreate = {
  category_id: PAINTING.id,
  description: "Water stain on the ceiling",
  address: { line1: "12 Main St", city: "Newark", state: "NJ", zip_code: "07102" },
  intake_answers: { surface: "ceiling", furnished: false },
  media_keys: [],
};
const QUOTE: QuoteCreate = {
  amount_cents: 10_000,
  scope: "Paint the hallway.",
  duration_minutes: 60,
  proposed_start_at: "2026-10-30T13:00:00.000Z",
  fee_rate_bps: 1500,
};

let fetchMock: FetchMock;
let client: QueryClient;

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

/** Holds every mutation at the MutationCache's `onMutate` until released. */
function holdMutations() {
  const gate = deferred<void>();
  client.getMutationCache().config.onMutate = () => gate.promise;
  return gate;
}

/** A real login as another account while the mutation is held. */
async function anotherAccountSignsIn(): Promise<void> {
  fetchMock.mockResolvedValueOnce(jsonResponse(200, { ...authResponse(2), user: OTHER }));
  await act(() => login({ email: "b@example.com", password: "fixture" }));
  expect(sessionStore.getState()).toMatchObject({ status: "signedIn", accessToken: "access-2" });
}

/** Every call that went out, but the login itself. */
const sent = () => fetchMock.mock.calls.filter((call) => callPath(call) !== "/v1/auth/login");

beforeEach(() => {
  fetchMock = installFetchMock();
  fetchMock.mockImplementation(async (...call) =>
    callPath(call) === "/v1/auth/logout" ? jsonResponse(204) : errorResponse(500, "internal_error"),
  );
  resetSecureStore();
  resetDraft();
  client = new QueryClient({
    defaultOptions: {
      queries: { gcTime: Infinity, retry: false },
      mutations: { gcTime: Infinity },
    },
  });
  attachQueryClient(client);
  sessionStore.setState({
    ...SIGNED_OUT,
    status: "signedIn",
    user,
    accessToken: "access-1",
    accessTokenExpiresAt: Date.now() + 900_000,
  });
});

describe("a mutation held before the session changes sends nothing (#401)", () => {
  it("the request: neither A's body nor A's Idempotency-Key goes out under B's token", async () => {
    const gate = holdMutations();
    const { result } = await renderHook(() => useSendRequest(), { wrapper });
    const callbacks = { onSent: jest.fn(), onFailed: jest.fn() };
    let sending: Promise<void> = Promise.resolve();
    await act(async () => {
      sending = result.current.send(REQUEST, callbacks);
    });

    await anotherAccountSignsIn();
    await act(async () => {
      gate.resolve();
      await sending;
    });

    expect(sent()).toEqual([]);
    // The answer belonged to A's session: B is told nothing.
    expect(callbacks.onSent).not.toHaveBeenCalled();
    expect(callbacks.onFailed).not.toHaveBeenCalled();
  });

  it("the pro's quote: A's price never goes out under B's token", async () => {
    const gate = holdMutations();
    const { result } = await renderHook(() => useSendQuote(DISPATCH_ID), { wrapper });
    const callbacks = { onSent: jest.fn(), onFailed: jest.fn() };
    await act(async () => result.current.send(QUOTE, callbacks));

    await anotherAccountSignsIn();
    await act(async () => gate.resolve());

    await waitFor(() => expect(callbacks.onFailed).toHaveBeenCalledWith("signedOut"));
    expect(sent()).toEqual([]);
    expect(callbacks.onSent).not.toHaveBeenCalled();
  });

  it("accepting a quote: A's accept never goes out under B's token", async () => {
    const gate = holdMutations();
    const { result } = await renderHook(() => useAcceptQuote(REQUEST_ID), { wrapper });
    const onDone = jest.fn();
    await act(async () => result.current.accept(QUOTE_ID, onDone));

    await anotherAccountSignsIn();
    await act(async () => gate.resolve());

    await waitFor(() => expect(onDone).toHaveBeenCalledWith("signedOut"));
    expect(sent().filter((call) => callPath(call).endsWith("/accept"))).toEqual([]);
  });

  it("a sign-out while the request is held sends nothing either", async () => {
    const gate = holdMutations();
    const { result } = await renderHook(() => useSendRequest(), { wrapper });
    const callbacks = { onSent: jest.fn(), onFailed: jest.fn() };
    let sending: Promise<void> = Promise.resolve();
    await act(async () => {
      sending = result.current.send(REQUEST, callbacks);
    });

    await act(() => logout());
    await act(async () => {
      gate.resolve();
      await sending;
    });

    expect(sent()).toEqual([]);
    expect(callbacks.onSent).not.toHaveBeenCalled();
    expect(callbacks.onFailed).not.toHaveBeenCalled();
  });
});
