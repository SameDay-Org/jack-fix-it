import type { components, paths } from "@jack/shared";

/** API paths that accept GET. */
type GetPath = {
  [P in keyof paths]: paths[P] extends { get: object } ? P : never;
}[keyof paths];

/** The JSON body of a GET path's 200 response, from the OpenAPI schema. */
type GetResponse<P extends GetPath> = paths[P] extends {
  get: { responses: { 200: { content: { "application/json": infer Body } } } };
}
  ? Body
  : never;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string | undefined,
    /** The refusal's Retry-After in whole seconds (a 429's), null when it gave no usable one. */
    readonly retryAfterSeconds: number | null = null,
    /** The shortest password the server takes, when a 422 says one was shorter (#856). */
    readonly minLength: number | null = null,
    /** The longest one, when a 422 says a password was longer. */
    readonly maxLength: number | null = null,
  ) {
    super(`API request failed with status ${status}${code ? ` (${code})` : ""}`);
    this.name = "ApiError";
  }
}

/** An agent who does not hold the permission a staff route asks for (#724), and no other refusal. */
export function lacksPermission(failure: unknown): boolean {
  return (
    failure instanceof ApiError && failure.status === 403 && failure.code === "permission_required"
  );
}

/**
 * A refusal of who asks: no session that is good any more (401), or not theirs to ask (403). Every
 * other one, a limit (429) or a value it does not take (422), says nothing of what they may see.
 */
export function refusesReader(failure: unknown): boolean {
  return failure instanceof ApiError && (failure.status === 401 || failure.status === 403);
}

/** The API sends Retry-After as whole seconds; anything else (a date, junk, 0) is no wait. */
function retryAfterSeconds(response: Response): number | null {
  const value = response.headers.get("retry-after")?.trim() ?? "";
  if (!/^\d{1,6}$/.test(value)) return null;
  const seconds = Number(value);
  return seconds > 0 ? seconds : null;
}

/** API_TIMEOUT_MS: the longest wait on the API for one call, body included (never a literal). */
export function apiTimeoutMs(): number {
  const ms = Number(process.env.API_TIMEOUT_MS);
  if (!Number.isInteger(ms) || ms <= 0) {
    throw new Error("API_TIMEOUT_MS is not set to a positive whole number");
  }
  return ms;
}

function apiBaseUrl(): string {
  const url = process.env.API_INTERNAL_URL;
  if (!url) throw new Error("API_INTERNAL_URL is not set");
  return url;
}

/** The values of a path's `{placeholders}`, from the OpenAPI schema. */
type PathParams<Operation> = Operation extends { parameters: { path: infer Params } }
  ? Params
  : never;

/** The query string a path accepts, from the OpenAPI schema. */
type QueryParams<Operation> = Operation extends { parameters: { query?: infer Query } }
  ? Query
  : never;

/** What a call may add to RequestInit: the path's `{placeholders}` and its query string. */
export type ApiInit<Operation> = RequestInit & {
  params?: PathParams<Operation>;
  query?: QueryParams<Operation>;
};

type UrlParts = { params?: object; query?: object };

/**
 * The URL of an API path: each `{placeholder}` replaced by its value in `params`, URL-encoded,
 * and `query` appended (null and undefined values are left out). A placeholder without a
 * value, or with one that would change the path (empty, `.` or `..`), throws: a call never
 * reaches another route than the one it names.
 */
export function apiUrl(path: string, parts?: UrlParts): URL {
  const params: Record<string, unknown> = { ...parts?.params };
  const filled = path.replace(/\{([^}]+)\}/g, (_, name: string) => {
    const value = params[name];
    if (typeof value !== "string" || value === "" || value === "." || value === "..") {
      throw new Error(`API path parameter ${name} is missing or invalid`);
    }
    return encodeURIComponent(value);
  });
  const url = new URL(filled, apiBaseUrl());
  for (const [name, value] of Object.entries({ ...parts?.query })) {
    if (value !== undefined && value !== null) url.searchParams.set(name, String(value));
  }
  return url;
}

/** `init` without the fields fetch does not know. */
function fetchInit(init: (RequestInit & UrlParts) | undefined): RequestInit {
  const rest: RequestInit & UrlParts = { ...init };
  delete rest.params;
  delete rest.query;
  return rest;
}

/** The error contract's body; only a 422 on a password's length carries the limit (#856). */
type ErrorBody = {
  error?: Partial<components["schemas"]["PasswordLengthErrorResponse"]["error"]>;
};

/** A length as the API sends one (a whole number, 1 or more); anything else is none. */
function lengthLimit(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : null;
}

/** A refusal's code; anything but text is none, and never what stops the refusal being read. */
function errorCode(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

/** What a refused call throws: the status, the code and what else the API said to go by. */
async function refusal(response: Response): Promise<ApiError> {
  let error: ErrorBody["error"];
  try {
    error = ((await response.json()) as ErrorBody).error;
  } catch {
    // No JSON to read: the status alone says it.
  }
  return new ApiError(
    response.status,
    errorCode(error?.code),
    retryAfterSeconds(response),
    lengthLimit(error?.min_length),
    lengthLimit(error?.max_length),
  );
}

/**
 * Server-side GET against the API (Railway private network). Throws ApiError on non-2xx, and
 * the fetch's TimeoutError when the API takes longer than API_TIMEOUT_MS.
 */
export async function apiGet<P extends GetPath>(
  path: P,
  init?: ApiInit<paths[P]["get"]>,
): Promise<GetResponse<P>> {
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  // The signal stays armed while the body is read, so a stalled body times out too.
  const response = await fetch(apiUrl(path, init), {
    ...fetchInit(init),
    method: "GET",
    headers,
    signal: AbortSignal.timeout(apiTimeoutMs()),
  });
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as GetResponse<P>;
}

/** API paths that accept POST. */
type PostPath = {
  [P in keyof paths]: paths[P] extends { post: object } ? P : never;
}[keyof paths];

/** The JSON of a request body: undefined when there is none, and also when it may be left out. */
type JsonBody<RequestBody> = RequestBody extends { content: { "application/json": infer Body } }
  ? Body
  : undefined;

/** The JSON request body of a POST path, from the OpenAPI schema. */
type PostBody<P extends PostPath> = JsonBody<paths[P]["post"]["requestBody"]>;

/** The JSON body of a POST path's 200 or 201 response; undefined for one without a body. */
type PostResponse<P extends PostPath> = paths[P] extends {
  post: { responses: { 200: { content: { "application/json": infer Body } } } };
}
  ? Body
  : paths[P] extends {
        post: { responses: { 201: { content: { "application/json": infer Body } } } };
      }
    ? Body
    : undefined;

/**
 * Server-side POST against the API, with a JSON body when the path takes one (`undefined`
 * for a path without a body: nothing is sent). Throws ApiError on non-2xx.
 */
export async function apiPost<P extends PostPath>(
  path: P,
  body: PostBody<P>,
  init?: ApiInit<paths[P]["post"]>,
): Promise<PostResponse<P>> {
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  if (body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(apiUrl(path, init), {
    ...fetchInit(init),
    method: "POST",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    signal: AbortSignal.timeout(apiTimeoutMs()), // body read included, as in apiGet
  });
  if (!response.ok) throw await refusal(response);
  // A 204, or a 202 that only says "accepted" (POST /v1/waitlist), has no body to read.
  const text = await response.text();
  if (text === "") return undefined as PostResponse<P>;
  return JSON.parse(text) as PostResponse<P>;
}

/** API paths that accept PATCH. */
type PatchPath = {
  [P in keyof paths]: paths[P] extends { patch: object } ? P : never;
}[keyof paths];

/** The JSON request body of a PATCH path, from the OpenAPI schema. */
type PatchBody<P extends PatchPath> = paths[P] extends {
  patch: { requestBody: { content: { "application/json": infer Body } } };
}
  ? Body
  : never;

/** The JSON body of a PATCH path's 200 response. */
type PatchResponse<P extends PatchPath> = paths[P] extends {
  patch: { responses: { 200: { content: { "application/json": infer Body } } } };
}
  ? Body
  : never;

/** Server-side PATCH of a JSON body against the API. Throws ApiError on non-2xx. */
export async function apiPatch<P extends PatchPath>(
  path: P,
  body: PatchBody<P>,
  init?: ApiInit<paths[P]["patch"]>,
): Promise<PatchResponse<P>> {
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  headers.set("Content-Type", "application/json");
  const response = await fetch(apiUrl(path, init), {
    ...fetchInit(init),
    method: "PATCH",
    headers,
    body: JSON.stringify(body),
    cache: "no-store",
    signal: AbortSignal.timeout(apiTimeoutMs()), // body read included, as in apiGet
  });
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as PatchResponse<P>;
}

/** API paths that accept PUT. */
type PutPath = {
  [P in keyof paths]: paths[P] extends { put: object } ? P : never;
}[keyof paths];

/** The JSON request body of a PUT path, from the OpenAPI schema. */
type PutBody<P extends PutPath> = paths[P] extends {
  put: { requestBody: { content: { "application/json": infer Body } } };
}
  ? Body
  : never;

/** The JSON body of a PUT path's 200 response; undefined for one without a body. */
type PutResponse<P extends PutPath> = paths[P] extends {
  put: { responses: { 200: { content: { "application/json": infer Body } } } };
}
  ? Body
  : undefined;

/** Server-side PUT of a JSON body against the API. Throws ApiError on non-2xx. */
export async function apiPut<P extends PutPath>(
  path: P,
  body: PutBody<P>,
  init?: ApiInit<paths[P]["put"]>,
): Promise<PutResponse<P>> {
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  headers.set("Content-Type", "application/json");
  const response = await fetch(apiUrl(path, init), {
    ...fetchInit(init),
    method: "PUT",
    headers,
    body: JSON.stringify(body),
    cache: "no-store",
    signal: AbortSignal.timeout(apiTimeoutMs()), // body read included, as in apiGet
  });
  if (!response.ok) throw await refusal(response);
  const text = await response.text(); // a 204 has none
  return (text === "" ? undefined : JSON.parse(text)) as PutResponse<P>;
}
