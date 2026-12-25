import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react-native";
import { createElement, type ReactNode } from "react";

import { ApiError, apiGet, apiPost, NetworkError, SessionExpiredError } from "@/api";

import {
  flattenOpportunities,
  isOpportunityDenied,
  OPPORTUNITIES_QUERY_KEY,
} from "../../pro-home/useOpportunities";
import type { QuoteCreate } from "../quoteDraft";
import { opportunityQueryKey, opportunityQueryOptions } from "../useOpportunity";
import { sendFailureOf, useSendQuote, type SentQuote } from "../useSendQuote";
import { detail, DISPATCH_ID, newQueryClient, NOW, page, summary } from "./helpers";

jest.mock("@/api", () => ({
  ...jest.requireActual("../../../api/errors"),
  apiGet: jest.fn(),
  apiPost: jest.fn(),
  sessionGeneration: () => 1,
}));

const BODY: QuoteCreate = {
  amount_cents: 10_000,
  scope: "Paint the hallway.",
  duration_minutes: 60,
  proposed_start_at: "2026-10-30T13:00:00.000Z",
  fee_rate_bps: 1500,
};

const feeChanged = (numbers?: Record<string, number>) =>
  new ApiError(409, "fee_rate_changed", undefined, numbers);

function seededClient(): QueryClient {
  const client = newQueryClient();
  client.setQueryData(OPPORTUNITIES_QUERY_KEY, {
    pages: [page([summary(1, { dispatch_id: DISPATCH_ID }), summary(2)])],
    pageParams: [undefined],
  });
  client.setQueryData(opportunityQueryKey(DISPATCH_ID), detail());
  return client;
}

const renderSend = (client: QueryClient) =>
  renderHook(() => useSendQuote(DISPATCH_ID), {
    wrapper: ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children),
  });

const listed = (client: QueryClient) =>
  flattenOpportunities(client.getQueryData(OPPORTUNITIES_QUERY_KEY)).map((i) => i.dispatch_id);

beforeEach(() => jest.mocked(apiPost).mockReset());

describe("useSendQuote", () => {
  it("sends one POST however fast the calls come, and another once that one settled", async () => {
    let fail: (error: unknown) => void = () => undefined;
    jest.mocked(apiPost).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          fail = reject;
        }),
    );
    const onFailed = jest.fn();
    const { result } = await renderSend(seededClient());

    await act(async () => {
      result.current.send(BODY, { onSent: jest.fn(), onFailed });
      result.current.send(BODY, { onSent: jest.fn(), onFailed });
    });
    expect(apiPost).toHaveBeenCalledTimes(1);

    await act(async () => fail(new NetworkError(false)));
    await waitFor(() => expect(onFailed).toHaveBeenCalledWith("unconfirmed"));
    jest.mocked(apiPost).mockRejectedValueOnce(new NetworkError(true));
    await act(async () => result.current.send(BODY, { onSent: jest.fn(), onFailed }));
    await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(2));
  });

  it("forgets the opportunity on a 201 even when the form closed before the answer", async () => {
    let answer: (quote: SentQuote) => void = () => undefined;
    jest.mocked(apiPost).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answer = resolve as (quote: SentQuote) => void;
        }),
    );
    const client = seededClient();
    const onSent = jest.fn();
    const { result, unmount } = await renderSend(client);

    await act(async () => result.current.send(BODY, { onSent, onFailed: jest.fn() }));
    await unmount();
    await act(async () => answer({} as SentQuote));

    await waitFor(() => expect(listed(client)).toEqual([summary(2).dispatch_id]));
    expect(client.getQueryData(opportunityQueryKey(DISPATCH_ID))).toBeUndefined();
    expect(onSent).not.toHaveBeenCalled();
  });

  it("keeps the opportunity listed after a failure the pro can retry", async () => {
    jest.mocked(apiPost).mockRejectedValueOnce(new ApiError(422, "validation_error"));
    const client = seededClient();
    const onFailed = jest.fn();
    const { result } = await renderSend(client);

    await act(async () => result.current.send(BODY, { onSent: jest.fn(), onFailed }));
    await waitFor(() => expect(onFailed).toHaveBeenCalledWith("invalid"));
    expect(listed(client)).toContain(DISPATCH_ID);
  });

  it("refused for the fee (#884), sends nothing more and leaves the opportunity with the fee now", async () => {
    let refuse: (error: unknown) => void = () => undefined;
    jest.mocked(apiPost).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          refuse = reject;
        }),
    );
    const client = seededClient();
    const key = opportunityQueryKey(DISPATCH_ID);
    client.setQueryData(key, detail(), { updatedAt: NOW });
    // Another screen reads it while the quote is out, before the fee changed: that read answers with
    // the old fee after the refusal.
    let answerOld: (value: unknown) => void = () => undefined;
    jest.mocked(apiGet).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answerOld = resolve as (value: unknown) => void;
        }),
    );
    const onFailed = jest.fn();
    const { result } = await renderSend(client);

    await act(async () => result.current.send(BODY, { onSent: jest.fn(), onFailed }));
    const oldRead = client.fetchQuery(opportunityQueryOptions(DISPATCH_ID)).catch(() => undefined);
    await act(async () => refuse(feeChanged({ fee_rate_bps: 2500 })));
    await waitFor(() => expect(onFailed).toHaveBeenCalledWith("feeChanged"));
    await act(async () => {
      answerOld(detail());
      await oldRead;
    });

    expect(client.getQueryData(key)).toEqual(detail({ take_rate_bps: 2500 }));
    // Read again as soon as a screen shows it, and its media as old as they were.
    expect(client.getQueryState(key)).toMatchObject({ isInvalidated: true, dataUpdatedAt: NOW });
    expect(listed(client)).toContain(DISPATCH_ID);
    expect(apiPost).toHaveBeenCalledTimes(1);
  });

  it("cancels a read still out before it sends: that read's late answer opens nothing again", async () => {
    let answerLate: (value: unknown) => void = () => undefined;
    jest.mocked(apiGet).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answerLate = resolve as (value: unknown) => void;
        }),
    );
    jest.mocked(apiPost).mockResolvedValueOnce({} as SentQuote);
    const client = seededClient();
    const read = client.fetchQuery(opportunityQueryOptions(DISPATCH_ID)).catch(() => undefined);
    const onSent = jest.fn();
    const { result } = await renderSend(client);

    await act(async () => result.current.send(BODY, { onSent, onFailed: jest.fn() }));
    await waitFor(() => expect(onSent).toHaveBeenCalled());
    await act(async () => {
      answerLate(detail({ take_rate_bps: 2500 }));
      await read;
    });

    // Quoted: no longer the pro's opportunity, whatever a read from before the press says.
    expect(isOpportunityDenied(client, DISPATCH_ID)).toBe(true);
    expect(client.getQueryData(opportunityQueryKey(DISPATCH_ID))).toBeUndefined();
    expect(listed(client)).toEqual([summary(2).dispatch_id]);
  });

  it.each([
    ["a lost answer", new NetworkError(true)],
    ["a 422, whose cap may be new", new ApiError(422, "validation_error")],
  ])("reads the opportunity again after %s", async (_, error) => {
    jest.mocked(apiPost).mockRejectedValueOnce(error);
    const client = seededClient();
    const onFailed = jest.fn();
    const { result } = await renderSend(client);

    await act(async () => result.current.send(BODY, { onSent: jest.fn(), onFailed }));
    await waitFor(() => expect(onFailed).toHaveBeenCalled());
    expect(client.getQueryState(opportunityQueryKey(DISPATCH_ID))?.isInvalidated).toBe(true);
    expect(client.getQueryData(opportunityQueryKey(DISPATCH_ID))).toEqual(detail());
  });

  it("refused for the fee after the opportunity left the cache, does not bring it back", async () => {
    jest.mocked(apiPost).mockRejectedValueOnce(feeChanged({ fee_rate_bps: 2500 }));
    const client = newQueryClient();
    const onFailed = jest.fn();
    const { result } = await renderSend(client);

    await act(async () => result.current.send(BODY, { onSent: jest.fn(), onFailed }));
    await waitFor(() => expect(onFailed).toHaveBeenCalledWith("feeChanged"));
    expect(client.getQueryState(opportunityQueryKey(DISPATCH_ID))).toBeUndefined();
  });
});

describe("a send that may have stored the quote (#884)", () => {
  const OTHER = summary(2).dispatch_id;
  /** Hook results on one session's cache: two forms of one request, and one of another. */
  async function renderForms() {
    const client = seededClient();
    const { result } = await renderHook(
      () => ({
        first: useSendQuote(DISPATCH_ID),
        again: useSendQuote(DISPATCH_ID),
        other: useSendQuote(OTHER),
      }),
      {
        wrapper: ({ children }: { children: ReactNode }) =>
          createElement(QueryClientProvider, { client }, children),
      },
    );
    type Form = "first" | "again" | "other";
    /** Past the cache's own timer: then "no change" is an answer, not a stale look. */
    const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    /** A send from that form; it gives what answers it. */
    const send = async (form: Form) => {
      let settlers: { answer: (value: unknown) => void; fail: (error: unknown) => void };
      jest.mocked(apiPost).mockImplementationOnce(
        () =>
          new Promise((resolve, reject) => {
            settlers = { answer: resolve as (value: unknown) => void, fail: reject };
          }),
      );
      const calls = jest.mocked(apiPost).mock.calls.length;
      await act(async () =>
        result.current[form].send(BODY, { onSent: jest.fn(), onFailed: jest.fn() }),
      );
      await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(calls + 1));
      await settle();
      return {
        answer: async () => {
          await act(async () => settlers.answer({}));
          await settle();
        },
        fail: async (error: unknown) => {
          await act(async () => settlers.fail(error));
          await settle();
        },
      };
    };
    const unsure = () => {
      const { first, again, other } = result.current;
      return { first: first.unconfirmed, again: again.unconfirmed, other: other.unconfirmed };
    };
    return { send, unsure };
  }
  const NOBODY = { first: false, again: false, other: false };
  const BOTH = { first: true, again: true, other: false };

  it("is told apart by request, and a lost answer lasts", async () => {
    const { send, unsure } = await renderForms();
    expect(unsure()).toEqual(NOBODY);
    await (await send("first")).fail(new NetworkError(true));
    expect(unsure()).toEqual(BOTH);
    await (await send("other")).fail(new ApiError(503, "unavailable"));
    expect(unsure()).toEqual({ first: true, again: true, other: true });
  });

  it.each<[string, unknown]>([
    ["the fee", feeChanged({ fee_rate_bps: 2500 })],
    ["a field", new ApiError(422, "validation_error")],
    ["a closed request", new ApiError(409, "not_quotable")],
    ["a request that is not theirs", new ApiError(404, "not_found")],
  ])("a refusal for %s answers for its own send, never for the one before", async (_, refusal) => {
    const { send, unsure } = await renderForms();
    await (await send("first")).fail(refusal);
    expect(unsure()).toEqual(NOBODY);

    await (await send("first")).fail(new NetworkError(true));
    await (await send("first")).fail(refusal);
    expect(unsure()).toEqual(BOTH);
  });

  it.each<
    [
      string,
      (post: Awaited<ReturnType<Awaited<ReturnType<typeof renderForms>>["send"]>>) => Promise<void>,
    ]
  >([
    ["a 201", (post) => post.answer()],
    ["a 409 quote_exists", (post) => post.fail(new ApiError(409, "quote_exists"))],
  ])(
    "%s keeps it: the quote is stored, and its opportunity answers 404 from then on",
    async (_, end) => {
      const { send, unsure } = await renderForms();
      await end(await send("first"));
      expect(unsure()).toEqual(BOTH);
    },
  );

  it("never says it of the form's own send, not for one frame", async () => {
    let fail: (error: unknown) => void = () => undefined;
    jest.mocked(apiPost).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          fail = reject;
        }),
    );
    const frames: string[] = [];
    const client = seededClient();
    const { result } = await renderHook(
      () => {
        const form = useSendQuote(DISPATCH_ID);
        frames.push(
          `${form.sending ? "sending" : "still"}, ${form.unconfirmed ? "unsure" : "sure"}`,
        );
        return form;
      },
      {
        wrapper: ({ children }: { children: ReactNode }) =>
          createElement(QueryClientProvider, { client }, children),
      },
    );
    const onFailed = jest.fn();
    await act(async () => result.current.send(BODY, { onSent: jest.fn(), onFailed }));
    await waitFor(() => expect(result.current.sending).toBe(true));
    await act(async () => fail(feeChanged({ fee_rate_bps: 2500 })));
    await waitFor(() => expect(onFailed).toHaveBeenCalledWith("feeChanged"));
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    expect(new Set(frames)).toEqual(new Set(["still, sure", "sending, sure"]));
  });

  it("counts from the press for any other form of the request, until its own refusal", async () => {
    const { send, unsure } = await renderForms();
    const slow = await send("first");
    // The form it left from shows it on its way; one opened meanwhile can't say it wasn't sent.
    expect(unsure()).toEqual({ first: false, again: true, other: false });

    const quick = await send("again");
    expect(unsure()).toEqual(BOTH);
    await quick.fail(feeChanged({ fee_rate_bps: 2500 }));
    expect(unsure()).toEqual({ first: false, again: true, other: false });
    await slow.fail(feeChanged({ fee_rate_bps: 2500 }));
    expect(unsure()).toEqual(NOBODY);
  });
});

describe("a lost send in the app's own cache (#941)", () => {
  // The other clients here keep everything (`gcTime`); this one forgets as the app's does.
  const HALF_AN_HOUR = 30 * 60_000;

  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it("is still known half an hour after its form closed", async () => {
    const client = new QueryClient();
    client.setQueryData(["read-and-left"], "anything");
    jest.mocked(apiGet).mockRejectedValue(new NetworkError(false));
    jest.mocked(apiPost).mockRejectedValueOnce(new NetworkError(true));

    const form = await renderSend(client);
    await act(async () =>
      form.result.current.send(BODY, { onSent: jest.fn(), onFailed: jest.fn() }),
    );
    await act(async () => jest.advanceTimersByTimeAsync(1000));
    expect(form.result.current.unconfirmed).toBe(true);
    await form.unmount();
    await act(async () => jest.advanceTimersByTimeAsync(HALF_AN_HOUR));
    // The wait is long enough to count: this cache forgot what nothing asks to keep.
    expect(client.getQueryData(["read-and-left"])).toBeUndefined();

    const again = await renderSend(client);
    await act(async () => jest.advanceTimersByTimeAsync(10));
    expect(again.result.current.unconfirmed).toBe(true);
    await again.unmount();
    client.clear();
  });
});

describe("sendFailureOf", () => {
  it.each<[string, unknown, string]>([
    ["404", new ApiError(404, "not_found"), "gone"],
    ["409 not_quotable", new ApiError(409, "not_quotable"), "gone"],
    ["409 quote_exists", new ApiError(409, "quote_exists"), "alreadyQuoted"],
    ["409 with no code: its body was cut or empty", new ApiError(409, undefined), "unconfirmed"],
    ["409 with a code the app doesn't know", new ApiError(409, "conflict"), "unconfirmed"],
    ["not_quotable on another status", new ApiError(500, "not_quotable"), "unconfirmed"],
    ["409 fee_rate_changed", feeChanged({ fee_rate_bps: 2500 }), "feeChanged"],
    ["409 fee_rate_changed to no fee at all", feeChanged({ fee_rate_bps: 0 }), "feeChanged"],
    ["409 fee_rate_changed without the fee now", feeChanged(), "unconfirmed"],
    ["409 fee_rate_changed with a fee under 0%", feeChanged({ fee_rate_bps: -1 }), "unconfirmed"],
    [
      "409 fee_rate_changed with a fee over 100%",
      feeChanged({ fee_rate_bps: 10_001 }),
      "unconfirmed",
    ],
    ["422 with that code", new ApiError(422, "fee_rate_changed"), "invalid"],
    ["422", new ApiError(422, "validation_error"), "invalid"],
    ["503", new ApiError(503, "not_configured"), "unconfirmed"],
    ["500", new ApiError(500, undefined), "unconfirmed"],
    ["a network error", new NetworkError(false), "unconfirmed"],
    ["a timeout", new NetworkError(true), "unconfirmed"],
    ["an ended session", new SessionExpiredError(), "signedOut"],
  ])("%s is %s", (_, error, failure) => {
    expect(sendFailureOf(error)).toBe(failure);
  });
});
