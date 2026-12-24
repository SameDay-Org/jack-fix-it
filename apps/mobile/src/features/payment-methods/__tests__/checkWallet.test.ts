import type { QueryClient } from "@tanstack/react-query";

import { apiGet, ApiError, NetworkError, SessionExpiredError } from "@/api";

import { deferred } from "../../../api/__tests__/helpers";
import { checkWallet, PAYMENT_METHODS_QUERY_KEY } from "../api";
import type { Wallet } from "../cards";
import { newQueryClient, VISA, WALLET_PATH } from "./helpers";

jest.mock("@/api", () => {
  const session = { generation: 1 };
  return {
    ...jest.requireActual("../../../api/errors"),
    apiGet: jest.fn(),
    apiPost: jest.fn(),
    apiDelete: jest.fn(),
    mockSession: session,
    onSignOut: () => () => undefined,
    sessionGeneration: () => session.generation,
    isCurrentGeneration: (generation: number) => generation === session.generation,
  };
});
jest.mock("@/features/payments/paymentSheet", () => ({ openSetupSheet: jest.fn() }));
jest.mock("expo-haptics");

const session = jest.requireMock<{ mockSession: { generation: number } }>("@/api").mockSession;
const read = jest.mocked(apiGet) as unknown as jest.Mock<Promise<Wallet>, unknown[]>;

/** A cache as the payment finds it: the wallet never listed, listed empty, or listed with cards. */
const holding = (wallet: Wallet | undefined): QueryClient => {
  const client = newQueryClient();
  if (wallet) client.setQueryData<Wallet>(PAYMENT_METHODS_QUERY_KEY, wallet);
  return client;
};
const cached = (client: QueryClient) => client.getQueryData<Wallet>(PAYMENT_METHODS_QUERY_KEY);

beforeEach(() => {
  session.generation = 1;
  read.mockReset().mockResolvedValue([VISA]);
});

const UNKNOWN: [string, Wallet | undefined][] = [
  ["listed empty", []],
  ["never listed", undefined],
];

describe("checkWallet (#874)", () => {
  it.each(UNKNOWN)("a wallet %s is read again: a card saved since is found", async (_, before) => {
    const client = holding(before);

    await expect(checkWallet(client, 1)).resolves.toBe("saved");

    expect(read.mock.calls).toEqual([[WALLET_PATH, { auth: true, generation: 1 }]]);
    expect(cached(client)).toEqual([VISA]);
  });

  it.each(UNKNOWN)("a wallet %s that still has no card is empty", async (_, before) => {
    read.mockResolvedValue([]);
    const client = holding(before);

    await expect(checkWallet(client, 1)).resolves.toBe("empty");

    expect(read).toHaveBeenCalledTimes(1);
    expect(cached(client)).toEqual([]);
  });

  it("a wallet listed with a card is saved, and nothing is asked", async () => {
    const client = holding([VISA]);
    const before = cached(client);

    await expect(checkWallet(client, 1)).resolves.toBe("saved");

    expect(read).not.toHaveBeenCalled();
    expect(cached(client)).toBe(before);
  });

  it.each<[string, unknown, "failed" | "offline"]>([
    ["a 500", new ApiError(500, "internal_error"), "failed"],
    ["a 502", new ApiError(502, "stripe_error"), "failed"],
    ["a 503", new ApiError(503, "not_configured"), "failed"],
    ["a 429", new ApiError(429, "rate_limited"), "failed"],
    ["an answer that is no answer", new TypeError("Unexpected token <"), "failed"],
    ["no connection", new NetworkError(false), "offline"],
    ["no answer in time", new NetworkError(true), "offline"],
  ])("%s is neither a card nor no card, and leaves the cache alone", async (_, error, result) => {
    read.mockRejectedValue(error);
    for (const [, before] of UNKNOWN) {
      const client = holding(before);
      await expect(checkWallet(client, 1)).resolves.toBe(result);
      expect(cached(client)).toEqual(before);
    }
    expect(read).toHaveBeenCalledTimes(UNKNOWN.length);
  });

  it.each<[string, (answer: ReturnType<typeof deferred<Wallet>>) => void]>([
    ["a card", (answer) => answer.resolve([VISA])],
    ["no card", (answer) => answer.resolve([])],
    ["a 502", (answer) => answer.reject(new ApiError(502, "stripe_error"))],
    ["no connection", (answer) => answer.reject(new NetworkError(false))],
  ])("%s that answers a session gone meanwhile is ended, and nothing is kept", async (_, land) => {
    const answer = deferred<Wallet>();
    read.mockReturnValue(answer.promise);
    const client = holding(undefined);
    const check = checkWallet(client, 1);
    session.generation = 2;
    land(answer);

    await expect(check).resolves.toBe("ended");
    expect(cached(client)).toBeUndefined();
  });

  it("a session that expired on this read is ended", async () => {
    read.mockRejectedValue(new SessionExpiredError());
    await expect(checkWallet(holding([]), 1)).resolves.toBe("ended");
  });
});
