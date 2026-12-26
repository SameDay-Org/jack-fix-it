import type { paths } from "@jack/shared";

import { apiConfig } from "./config";
import { ApiError, NetworkError } from "./errors";

/** Paths that accept GET, from the OpenAPI schema. */
export type GetPath = {
  [P in keyof paths]: paths[P] extends { get: object } ? P : never;
}[keyof paths];

/** Paths that accept POST, from the OpenAPI schema. */
export type PostPath = {
  [P in keyof paths]: paths[P] extends { post: object } ? P : never;
}[keyof paths];

/** Paths that accept PATCH, from the OpenAPI schema. */
export type PatchPath = {
  [P in keyof paths]: paths[P] extends { patch: object } ? P : never;
}[keyof paths];

/** Paths that accept PUT, from the OpenAPI schema. */
export type PutPath = {
  [P in keyof paths]: paths[P] extends { put: object } ? P : never;
}[keyof paths];

/** Paths that accept DELETE, from the OpenAPI schema. */
export type DeletePath = {
  [P in keyof paths]: paths[P] extends { delete: object } ? P : never;
}[keyof paths];

/**
 * The JSON body of an operation's success response: 200, 201 or 202 with JSON, `undefined` for a
 * 202 without content (an accepted request, like the SMS code send) and for 204.
 */
type SuccessBody<Operation> = Operation extends { responses: infer Responses }
  ? Responses extends { 200: { content: { "application/json": infer Body } } }
    ? Body
    : Responses extends { 201: { content: { "application/json": infer Body } } }
      ? Body
      : Responses extends { 202: { content: { "application/json": infer Body } } }
        ? Body
        : Responses extends { 202: object }
          ? undefined
          : Responses extends { 204: object }
            ? undefined
            : never
  : never;

export type GetResponse<P extends GetPath> = SuccessBody<paths[P]["get"]>;
export type PostResponse<P extends PostPath> = SuccessBody<paths[P]["post"]>;
export type PatchResponse<P extends PatchPath> = SuccessBody<paths[P]["patch"]>;
export type PutResponse<P extends PutPath> = SuccessBody<paths[P]["put"]>;
export type DeleteResponse<P extends DeletePath> = SuccessBody<paths[P]["delete"]>;

/** The JSON request body a POST path takes; `undefined` for one that takes none (a quote's accept). */
export type PostBody<P extends PostPath> = paths[P]["post"] extends {
  requestBody: { content: { "application/json": infer Body } };
}
  ? Body
  : undefined;

/** The JSON request body a PATCH path takes: the fields to change, the rest left as they are. */
export type PatchBody<P extends PatchPath> = paths[P]["patch"] extends {
  requestBody: { content: { "application/json": infer Body } };
}
  ? Body
  : undefined;

/** The JSON request body a PUT path takes: the whole resource (a device registration). */
export type PutBody<P extends PutPath> = paths[P]["put"] extends {
  requestBody: { content: { "application/json": infer Body } };
}
  ? Body
  : undefined;

/** The JSON request body a DELETE path takes (a push token, kept out of the logged path). */
export type DeleteBody<P extends DeletePath> = paths[P]["delete"] extends {
  requestBody: { content: { "application/json": infer Body } };
}
  ? Body
  : undefined;

/** The `{name}` segments an operation declares, e.g. `{ request_id: string }`; `never` when it has none. */
type PathParams<Operation> = Operation extends { parameters: { path: infer Params } }
  ? Params
  : never;

export type GetParams<P extends GetPath> = PathParams<paths[P]["get"]>;
export type PostParams<P extends PostPath> = PathParams<paths[P]["post"]>;
export type PatchParams<P extends PatchPath> = PathParams<paths[P]["patch"]>;
export type PutParams<P extends PutPath> = PathParams<paths[P]["put"]>;
export type DeleteParams<P extends DeletePath> = PathParams<paths[P]["delete"]>;

type Method = "GET" | "POST" | "PATCH" | "PUT" | "DELETE";

const ACCEPTED = 202;

/** Query-string values; an `undefined` one is left out (an optional cursor on the first page). */
export type QueryParams = Readonly<Record<string, string | number | undefined>>;

export type SendOptions = {
  body?: unknown;
  accessToken?: string;
  signal?: AbortSignal;
  /** Values for the path's `{name}` segments. */
  params?: Readonly<Record<string, string>>;
  query?: QueryParams;
  /** Sent as the `Idempotency-Key` header: a create the server answers once per key. */
  idempotencyKey?: string;
};

const PATH_PARAM = /\{(\w+)\}/g;
const DOT_SEGMENT = /^\.{1,2}$/;

/**
 * Puts each `{name}` segment of an OpenAPI path in place, percent-encoded, so a value (an id from
 * a deep link, say) is always exactly one segment: it can add no `/`, `?` or `#`, and a `.` or `..`
 * that URL resolution would collapse is refused.
 */
export function fillPath(path: string, params: Readonly<Record<string, string>> = {}): string {
  return path.replace(PATH_PARAM, (_, name: string) => {
    const value = params[name];
    if (value === undefined || value === "" || DOT_SEGMENT.test(value)) {
      throw new Error(`Invalid value for the path parameter "${name}"`);
    }
    return encodeURIComponent(value);
  });
}

/** Joins the path onto the API base URL and refuses anything that lands on another host. */
function resolveUrl(path: string): URL {
  const url = new URL(path, apiConfig.baseUrl);
  // Credentials never leave the configured host, whatever string reached us at runtime.
  if (url.origin !== apiConfig.baseUrl.origin) {
    throw new Error("API path resolves outside the configured API host");
  }
  return url;
}

/** The error a cancelled caller gets back: its signal's reason, or a plain `AbortError`. */
export function abortError(signal: AbortSignal | undefined): unknown {
  const { reason } = (signal ?? {}) as { reason?: unknown };
  return reason ?? Object.assign(new Error("The request was cancelled"), { name: "AbortError" });
}

/** Rethrows a caller's cancellation, so nothing is sent on behalf of a request it gave up on. */
export function throwIfAborted(signal: AbortSignal | undefined): void {
  if (signal?.aborted) throw abortError(signal);
}

type ErrorBody = { code?: string; numbers?: Record<string, number> };

/** The contract's `error`: its code and its whole numbers. No text of it is kept on the error. */
async function readErrorBody(response: Response): Promise<ErrorBody> {
  try {
    const { error = {} } = (await response.json()) as { error?: Record<string, unknown> };
    const numbers = Object.entries(error).filter((entry): entry is [string, number] =>
      Number.isInteger(entry[1]),
    );
    return {
      code: typeof error.code === "string" ? error.code : undefined,
      numbers: Object.fromEntries(numbers),
    };
  } catch {
    return {};
  }
}

/**
 * One typed HTTP exchange with the API: JSON in, JSON out, the configured timeout, and the
 * contract's errors. The timeout and the caller's cancel hold until the body is read: headers can
 * arrive and the rest stall (#933). No session logic lives here; `client.ts` adds the bearer token
 * and the retry.
 */
export async function sendRequest<T>(
  method: Method,
  path: GetPath | PostPath | PatchPath | PutPath | DeletePath,
  options: SendOptions = {},
): Promise<T> {
  throwIfAborted(options.signal);
  const url = resolveUrl(fillPath(path, options.params));
  for (const [name, value] of Object.entries(options.query ?? {})) {
    if (value !== undefined) url.searchParams.set(name, String(value));
  }
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.accessToken) headers.Authorization = `Bearer ${options.accessToken}`;
  if (options.idempotencyKey !== undefined) headers["Idempotency-Key"] = options.idempotencyKey;

  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, apiConfig.timeoutMs);
  const forwardAbort = () => controller.abort();
  options.signal?.addEventListener("abort", forwardAbort, { once: true });

  let response: Response | undefined;
  try {
    response = await fetch(url.toString(), {
      method,
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: controller.signal,
    });
    if (response.status === 204) return undefined as T;
    if (!response.ok) {
      const { code, numbers } = await readErrorBody(response);
      throw new ApiError(response.status, code, response.headers, numbers);
    }
    // An accepted request answers 202 with an empty body (the contract types it `undefined`). A 202
    // that carries anything else must be JSON like any other answer: a malformed body is an error,
    // never a silent acceptance.
    if (response.status === ACCEPTED) {
      const text = await response.text();
      return (text === "" ? undefined : JSON.parse(text)) as T;
    }
    return (await response.json()) as T;
  } catch (error) {
    // The server's refusal came with the headers: it stands even if the time ran out on its body.
    if (error instanceof ApiError) throw error;
    if (timedOut) throw new NetworkError(true, error);
    // The caller cancelled and gets its own abort back; a malformed body is its own error.
    if (options.signal?.aborted || response) throw error;
    throw new NetworkError(false, error);
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", forwardAbort);
  }
}
