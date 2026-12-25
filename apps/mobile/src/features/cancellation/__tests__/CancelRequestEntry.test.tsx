import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";
import { router, useFocusEffect, useIsFocused } from "expo-router";
import type { ReactNode } from "react";
import { Alert, Pressable, Text, type AlertButton } from "react-native";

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
import { quote } from "../../quotes/__tests__/helpers";
import { useAcceptQuote } from "../../quotes/useAcceptQuote";
import { myRequestQueryKey } from "../../quotes/useMyRequest";
import { useRequestQuotes } from "../../quotes/useRequestQuotes";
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
  useFocusEffect: jest.fn(),
  useIsFocused: jest.fn(() => true),
}));

const REQUEST = created();
const DETAIL_PATH = `/v1/requests/${REQUEST.id}`;
const CANCEL_PATH = `/v1/requests/${REQUEST.id}/cancel`;
const QUOTES_PATH = `/v1/requests/${REQUEST.id}/quotes`;
const QUOTE = quote(1);
const ACCEPT_PATH = `${QUOTES_PATH}/${QUOTE.id}/accept`;
const OTHER_REQUEST_ID = "00000000-0000-4000-8000-0000000009ff";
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
let detailFails: boolean;
let holdReads: boolean;
let reads: ReturnType<typeof deferred<Response>>[];
let posts: ReturnType<typeof deferred<Response>>[];
let alert: jest.SpyInstance;

const calls = (path: string) => fetchMock.mock.calls.filter((call) => callPath(call) === path);
const toast = () => toastStore.getState().current;
const detail = () => client.getQueryData<{ status: RequestStatus }>(myRequestQueryKey(REQUEST.id));
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

/** Renders the entry once the request is read: its answer, not a tick count, decides the wait. */
async function renderEntry() {
  const view = await render(<CancelRequestEntry requestId={REQUEST.id} />, { wrapper });
  await waitFor(() =>
    expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.status).toBe("success"),
  );
  await act(settle);
  return view;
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

/**
 * The API answers the cancel the entry sent, or (an error) its answer is lost on the way; what it
 * reads again lands before the test goes on.
 */
async function answerCancel(answer: Response | Error) {
  await waitFor(() => expect(posts).toHaveLength(1));
  await act(async () => {
    if (answer instanceof Error) posts[0]?.reject(answer);
    else posts[0]?.resolve(answer);
    await settle();
  });
  await waitFor(() => expect(client.isFetching()).toBe(0));
  await act(settle);
}

beforeEach(async () => {
  status = "received";
  detailFails = false;
  holdReads = false;
  reads = [];
  posts = [];
  alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  jest.mocked(router.back).mockClear();
  jest.mocked(router.dismissTo).mockClear();
  jest.mocked(router.canGoBack).mockReturnValue(true);
  jest.mocked(useIsFocused).mockReturnValue(true);
  jest.mocked(useFocusEffect).mockClear();
  toastStore.setState({ current: null });
  fetchMock = installFetchMock();
  fetchMock.mockImplementation(async (...call) => {
    const path = callPath(call);
    if (path === DETAIL_PATH) {
      if (holdReads) {
        const read = deferred<Response>();
        reads.push(read);
        return read.promise;
      }
      return detailFails
        ? errorResponse(500, "internal_error")
        : jsonResponse(200, created({ status }));
    }
    if (path === QUOTES_PATH) {
      return jsonResponse(200, {
        items: [{ ...QUOTE, status: status === "accepted" ? "accepted" : "pending" }],
      });
    }
    if (path === ACCEPT_PATH) {
      status = "accepted";
      return jsonResponse(200, { ...QUOTE, status: "accepted" });
    }
    if (path === CANCEL_PATH) {
      const post = deferred<Response>();
      posts.push(post);
      return post.promise;
    }
    return errorResponse(404, "not_found");
  });
  resetSecureStore();
  // A settled accept leaves at once: no cache timer outlives the test.
  client = new QueryClient({
    defaultOptions: {
      queries: { gcTime: Infinity, retry: false },
      mutations: { gcTime: 0, retry: false },
    },
  });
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
    reads.forEach((read) => read.resolve(jsonResponse(200, created({ status }))));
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

  it("its question names no amount or card: Android draws it outside the capture block (#487)", async () => {
    // It opens over the quote list, where the payment panel holds the block while a payment is due.
    await renderEntry();
    await tapAndAnswer("Cancel request");
    const shown = alert.mock.calls.flatMap(([title, message, choices]) => [
      title,
      message ?? "",
      ...((choices ?? []) as AlertButton[]).map((choice) => choice.text ?? ""),
    ]);
    expect(shown.length).toBeGreaterThan(2);
    for (const text of shown) {
      expect(text).not.toMatch(/visa|mastercard|american express|amex|\d{4}|\d{2}[ /]\d{2}|\$/i);
    }
  });

  it("asks first, says it is free, and cancels once on confirm", async () => {
    await renderEntry();
    expect(screen.getByTestId("request-cancel").props.accessibilityHint).toBeUndefined();
    await tapAndAnswer("Cancel request");
    await answerCancel(jsonResponse(200, CANCELLED));
    expect(alert.mock.calls[0][0]).toBe("Cancel this request?");
    // The rule, never what happened to the money (#903): another phone may have paid meanwhile.
    expect(alert.mock.calls[0][1]).toBe(
      "Cancelling a request is free. Pros won't be able to send you quotes for it anymore.",
    );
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
      message: "This request can't be cancelled anymore.",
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
    expect(alert.mock.calls[0][1]).toBe(
      "Cancelar una solicitud es gratis. Los profesionales ya no podrán enviarte presupuestos para ella.",
    );
  });
});

describe("the action follows the request's status (#654 review B1)", () => {
  /** The request's screen in small: its quote list, the existing accept, and the entry. */
  function WithAccept() {
    useRequestQuotes(REQUEST.id);
    const { accept } = useAcceptQuote(REQUEST.id);
    return (
      <>
        <CancelRequestEntry requestId={REQUEST.id} />
        <Pressable testID="accept" onPress={() => accept(QUOTE.id, () => undefined)}>
          <Text>Accept</Text>
        </Pressable>
      </>
    );
  }

  async function acceptOnScreen(beforeAccept: () => void = () => undefined) {
    status = "quote_ready";
    await render(<WithAccept />, { wrapper });
    await screen.findByTestId("request-cancel");
    await waitFor(() => expect(client.isFetching()).toBe(0));
    await act(settle);
    beforeAccept();
    await fireEvent.press(screen.getByTestId("accept"));
    await waitFor(() => expect(calls(ACCEPT_PATH)).toHaveLength(1));
    await waitFor(() => expect(client.isFetching()).toBe(0));
    await act(settle);
  }

  it("is withdrawn once a quote is accepted on this screen, and the request is read again", async () => {
    await acceptOnScreen();
    expect(screen.queryByTestId("request-cancel")).toBeNull();
    expect(detail()?.status).toBe("accepted");
  });

  it("is withdrawn by the accept itself, even when the request can't be read again", async () => {
    let reads = 0;
    await acceptOnScreen(() => {
      reads = calls(DETAIL_PATH).length;
      detailFails = true;
    });
    expect(calls(DETAIL_PATH).length).toBeGreaterThan(reads);
    expect(detail()?.status).toBe("quote_ready");
    expect(screen.queryByTestId("request-cancel")).toBeNull();
  });

  it("reads the status again when the screen comes back into focus", async () => {
    await renderEntry();
    const [onFocus] = jest.mocked(useFocusEffect).mock.calls.at(-1) as [() => (() => void) | void];
    const reads = calls(DETAIL_PATH).length;
    status = "expired";
    await act(async () => {
      // The first focus is the mount, which already read it; the second is a return.
      const cleanups = [onFocus(), onFocus()];
      await settle();
      cleanups.forEach((cleanup) => cleanup?.());
    });
    await waitFor(() => expect(calls(DETAIL_PATH).length).toBeGreaterThan(reads));
    await waitFor(() => expect(screen.queryByTestId("request-cancel")).toBeNull());
  });

  it("stays back after a refusal even when the request can't be read again, until a read lands", async () => {
    status = "quote_ready";
    await renderEntry();
    await tapAndAnswer("Cancel request");
    detailFails = true;
    await answerCancel(errorResponse(409, "cancel_not_allowed"));
    expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.status).toBe("error");
    expect(detail()?.status).toBe("quote_ready");
    expect(screen.queryByTestId("request-cancel")).toBeNull();
    expect(toast()).toMatchObject({
      message: "This request can't be cancelled anymore.",
      tone: "danger",
    });

    // A read that lands after the refusal decides again, whatever it says.
    detailFails = false;
    await act(async () => {
      await client.refetchQueries({ queryKey: myRequestQueryKey(REQUEST.id) });
    });
    expect(await screen.findByTestId("request-cancel")).toBeTruthy();
  });
});

describe("a refusal outlives the request's screen (#654 Vault B1)", () => {
  /** Reads the request again; what its observers are told lands before the test goes on. */
  const readAgain = () =>
    act(async () => {
      await client.refetchQueries({ queryKey: myRequestQueryKey(REQUEST.id) });
      await settle();
    });

  /** The request's screen opened again over the same QueryClient, once its read has settled. */
  async function reopen() {
    const before = calls(DETAIL_PATH).length;
    const view = await render(<CancelRequestEntry requestId={REQUEST.id} />, { wrapper });
    await waitFor(() => expect(calls(DETAIL_PATH).length).toBeGreaterThan(before));
    await waitFor(() => expect(client.isFetching()).toBe(0));
    await act(settle);
    return view;
  }

  it.each([
    [404, "not_found"],
    [409, "cancel_not_allowed"],
  ] as const)(
    "keeps a %s refusal across leaving and reopening the request while reads fail: Cancel comes back only after a successful read",
    async (code, error) => {
      status = "quote_ready";
      const first = await renderEntry();
      await tapAndAnswer("Cancel request");
      detailFails = true;
      await answerCancel(errorResponse(code, error));
      expect(screen.queryByTestId("request-cancel")).toBeNull();
      // The status read before the refusal is still cached: it alone must not offer the action.
      expect(detail()?.status).toBe("quote_ready");

      await first.unmount();
      const second = await reopen();
      expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.status).toBe("error");
      expect(screen.queryByTestId("request-cancel")).toBeNull();

      await second.unmount();
      await reopen();
      expect(screen.queryByTestId("request-cancel")).toBeNull();

      detailFails = false;
      await readAgain();
      expect(await screen.findByTestId("request-cancel")).toBeTruthy();
    },
  );

  it("keeps a refusal whose read is still on its way when the request is reopened", async () => {
    status = "quote_ready";
    const first = await renderEntry();
    await tapAndAnswer("Cancel request");
    await waitFor(() => expect(posts).toHaveLength(1));
    holdReads = true;
    await act(async () => {
      posts[0]?.resolve(errorResponse(409, "cancel_not_allowed"));
      await settle();
    });
    expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.fetchStatus).toBe("fetching");
    expect(screen.queryByTestId("request-cancel")).toBeNull();

    await first.unmount();
    await render(<CancelRequestEntry requestId={REQUEST.id} />, { wrapper });
    await act(settle);
    expect(detail()?.status).toBe("quote_ready");
    expect(screen.queryByTestId("request-cancel")).toBeNull();

    holdReads = false;
    // Leaving the screen dropped the refusal's own read (nothing else watched it); the reopened
    // screen sent another, after the refusal: that one decides.
    expect(reads).toHaveLength(2);
    await act(async () => {
      reads[1]?.resolve(jsonResponse(200, created({ status: "quote_ready" })));
      await settle();
    });
    expect(await screen.findByTestId("request-cancel")).toBeTruthy();
  });

  it.each([
    [404, "not_found"],
    [409, "cancel_not_allowed"],
  ] as const)(
    "keeps a %s refusal when the read before it landed in the same millisecond: Cancel comes back only after a later read",
    async (code, error) => {
      status = "quote_ready";
      const first = await renderEntry();
      await tapAndAnswer("Cancel request");
      await waitFor(() => expect(posts).toHaveLength(1));
      // The clock is held so that a read and the refusal after it share a millisecond.
      const tick = Date.now() + 100;
      const now = jest.spyOn(Date, "now").mockReturnValue(tick);
      try {
        await act(async () => {
          await client.refetchQueries({ queryKey: myRequestQueryKey(REQUEST.id) });
          await settle();
        });
        expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.dataUpdatedAt).toBe(tick);
        holdReads = true;
        await act(async () => {
          posts[0]?.resolve(errorResponse(code, error));
          await settle();
        });
        expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.fetchStatus).toBe("fetching");
        expect(screen.queryByTestId("request-cancel")).toBeNull();

        await first.unmount();
        await render(<CancelRequestEntry requestId={REQUEST.id} />, { wrapper });
        await act(settle);
        expect(detail()?.status).toBe("quote_ready");
        expect(screen.queryByTestId("request-cancel")).toBeNull();

        // The reopened screen's read, sent after the refusal, lands a millisecond later and finds
        // the request open.
        now.mockReturnValue(tick + 1);
        expect(reads).toHaveLength(2);
        await act(async () => {
          reads[1]?.resolve(jsonResponse(200, created({ status: "quote_ready" })));
          await settle();
        });
        expect(await screen.findByTestId("request-cancel")).toBeTruthy();
      } finally {
        now.mockRestore();
      }
    },
  );

  it("is not lifted by a read sent before the refusal that lands after it", async () => {
    status = "quote_ready";
    await renderEntry();
    await tapAndAnswer("Cancel request");
    await waitFor(() => expect(posts).toHaveLength(1));
    holdReads = true;
    await act(async () => {
      void client.refetchQueries({ queryKey: myRequestQueryKey(REQUEST.id) });
      await settle();
    });
    expect(reads).toHaveLength(1);
    await act(async () => {
      posts[0]?.resolve(errorResponse(409, "cancel_not_allowed"));
      await settle();
    });
    // The refusal sent its own read and dropped the one already on its way.
    expect(reads).toHaveLength(2);

    const before = client.getQueryState(myRequestQueryKey(REQUEST.id))?.dataUpdatedAt;
    await act(async () => {
      reads[0]?.resolve(jsonResponse(200, created({ status: "quote_ready" })));
      // Several turns: an answer let land would have reached the cache and the screen by now.
      for (let turn = 0; turn < 5; turn += 1) await settle();
    });
    expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.dataUpdatedAt).toBe(before);
    expect(screen.queryByTestId("request-cancel")).toBeNull();

    await act(async () => {
      reads[1]?.resolve(jsonResponse(200, created({ status: "quote_ready" })));
      await settle();
    });
    expect(await screen.findByTestId("request-cancel")).toBeTruthy();
  });

  it("is not offered while the request's latest read failed, until a read succeeds", async () => {
    status = "quote_ready";
    await renderEntry();
    expect(screen.getByTestId("request-cancel")).toBeTruthy();
    detailFails = true;
    await readAgain();
    expect(detail()?.status).toBe("quote_ready");
    expect(screen.queryByTestId("request-cancel")).toBeNull();

    detailFails = false;
    await readAgain();
    expect(await screen.findByTestId("request-cancel")).toBeTruthy();
  });
});

describe("the cancel's answer moves only the screen that sent it (#654 review B2)", () => {
  type View = Awaited<ReturnType<typeof renderEntry>>;

  /** Sends a cancel, moves away with `leave` while it is on its way, then the API says 200. */
  async function answeredAfter(leave: (view: View) => unknown) {
    const view = await renderEntry();
    await tapAndAnswer("Cancel request");
    await waitFor(() => expect(posts).toHaveLength(1));
    await leave(view);
    status = "cancelled";
    await answerCancel(jsonResponse(200, CANCELLED));
    expect(toast()).toMatchObject({ message: "Your request was cancelled.", tone: "success" });
    expect(router.back).not.toHaveBeenCalled();
    expect(router.dismissTo).not.toHaveBeenCalled();
  }

  it("leaves the screen alone once the customer has left the request's screen", async () => {
    await answeredAfter((view) => view.unmount());
    expect(client.getQueryState(myRequestQueryKey(REQUEST.id))?.isInvalidated).toBe(true);
  });

  it("leaves the screen alone while another one is open over the request's screen", async () => {
    await answeredAfter((view) => {
      jest.mocked(useIsFocused).mockReturnValue(false);
      return view.rerender(<CancelRequestEntry requestId={REQUEST.id} />);
    });
  });

  it("leaves the screen alone once it shows another request", async () => {
    jest.mocked(router.canGoBack).mockReturnValue(false);
    await answeredAfter((view) =>
      view.rerender(<CancelRequestEntry requestId={OTHER_REQUEST_ID} />),
    );
  });
});

describe("a cancel whose answer never came is read again before anything is said (#654 review B3)", () => {
  type Unanswered = {
    name: string;
    answer: () => Response | Error;
    reads: RequestStatus | "unreadable";
    says: string;
    offered: boolean;
    back: boolean;
  };
  const lost = () => new TypeError("Network request failed");

  it.each<Unanswered>([
    {
      name: "lost after the cancel went through: said as a cancel",
      answer: lost,
      reads: "cancelled",
      says: "Your request was cancelled.",
      offered: false,
      back: true,
    },
    {
      name: "lost while a quote was accepted: it can't be cancelled anymore",
      answer: lost,
      reads: "accepted",
      says: "This request can't be cancelled anymore.",
      offered: false,
      back: false,
    },
    {
      name: "lost, and the request can't be read either: unconfirmed, and the action waits for a read",
      answer: lost,
      reads: "unreadable",
      says: "We couldn't confirm the cancel: the connection dropped. Try again when you're back online.",
      offered: false,
      back: false,
    },
    {
      name: "a server error with the request still open: unconfirmed, try again",
      answer: () => errorResponse(503, "unavailable"),
      reads: "quote_ready",
      says: "We couldn't confirm the cancel. Try again in a moment.",
      offered: true,
      back: false,
    },
  ])("$name", async ({ answer, reads, says, offered, back }) => {
    status = "quote_ready";
    await renderEntry();
    const before = calls(DETAIL_PATH).length;
    await tapAndAnswer("Cancel request");
    if (reads === "unreadable") detailFails = true;
    else status = reads;
    await answerCancel(answer());
    expect(calls(DETAIL_PATH).length).toBeGreaterThan(before);
    expect(toast()?.message).toBe(says);
    expect(toast()?.message).not.toMatch(/Nothing was cancelled/);
    expect(screen.queryByTestId("request-cancel") !== null).toBe(offered);
    expect(jest.mocked(router.back).mock.calls.length > 0).toBe(back);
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
