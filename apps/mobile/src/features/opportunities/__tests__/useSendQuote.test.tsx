import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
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
import { sendFailureOf, useQuoteUnconfirmed, useSendQuote, type SentQuote } from "../useSendQuote";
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

describe("useQuoteUnconfirmed", () => {
  it("knows each request's send apart, until that request's fee is refused", async () => {
    const client = seededClient();
    const other = summary(2).dispatch_id;
    const { result } = await renderHook(
      () => ({
        first: useSendQuote(DISPATCH_ID),
        second: useSendQuote(other),
        unsure: [useQuoteUnconfirmed(DISPATCH_ID), useQuoteUnconfirmed(other)],
      }),
      {
        wrapper: ({ children }: { children: ReactNode }) =>
          createElement(QueryClientProvider, { client }, children),
      },
    );
    const fails = async (which: "first" | "second", error: unknown) => {
      jest.mocked(apiPost).mockRejectedValueOnce(error);
      const onFailed = jest.fn();
      await act(async () => result.current[which].send(BODY, { onSent: jest.fn(), onFailed }));
      await waitFor(() => expect(onFailed).toHaveBeenCalled());
      // The cache tells its readers on a timer: past it, "no change" is an answer, not a stale look.
      await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    };
    expect(result.current.unsure).toEqual([false, false]);

    await fails("first", new NetworkError(true));
    expect(result.current.unsure).toEqual([true, false]);
    await fails("first", new NetworkError(true));
    await fails("second", new NetworkError(false));
    expect(result.current.unsure).toEqual([true, true]);

    // A field the API refuses is checked before it looks for a quote: no proof.
    await fails("first", new ApiError(422, "validation_error"));
    expect(result.current.unsure).toEqual([true, true]);
    await fails("first", feeChanged({ fee_rate_bps: 2500 }));
    expect(result.current.unsure).toEqual([false, true]);
  });
});

describe("sendFailureOf", () => {
  it.each<[string, unknown, string]>([
    ["404", new ApiError(404, "not_found"), "gone"],
    ["409 not_quotable", new ApiError(409, "not_quotable"), "gone"],
    ["409 quote_exists", new ApiError(409, "quote_exists"), "alreadyQuoted"],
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
