import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react-native";
import type { ApiSchema } from "@jack/shared";
import type { ReactNode } from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { ApiError, logout, NetworkError, SessionExpiredError } from "@/api";
import i18n from "@/i18n";

import {
  callBody,
  callPath,
  callsTo,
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
import { METRICS, SIGNED_OUT } from "../../auth/__tests__/helpers";
import { customerJob } from "../../jobs/__tests__/helpers";
import { proJob } from "../../pro-jobs/__tests__/helpers";
import { MESSAGE_MAX, sendFailureOf } from "../api";
import { ContactScreen } from "../ContactScreen";
import { forgetForm, updateDraft } from "../draft";
import { useContactForm } from "../useContactForm";

jest.mock(
  "../../../api/config",
  () => jest.requireActual("../../../api/__tests__/helpers").configMock,
);
jest.mock(
  "expo-secure-store",
  () => jest.requireActual("../../../api/__tests__/helpers").secureStoreMock,
);
/** The route's search params: `request` when the form was opened from a job screen. */
let mockParams: { request?: string } = {};
// A screen rendered on its own: focused, nothing navigating (the job hooks read the focus).
jest.mock("expo-router", () => ({
  ...jest.requireActual("../../home/__tests__/helpers").homeRouterMock(),
  router: { push: jest.fn(), back: jest.fn(), canGoBack: jest.fn(() => true), replace: jest.fn() },
  useLocalSearchParams: () => mockParams,
}));
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

type Answer = ReturnType<typeof deferred<Response>>;

// Words no other string on the screen holds, so a leak of the message is easy to spot.
const MESSAGE = "  The plumber left zanahoria-7 under the sink.  ";
const REQUEST_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7";
const REQUEST_CODE = "JF-000124";
const JOB = customerJob({ status: "in_progress" });

let fetchMock: FetchMock;
let client: QueryClient;
/** One entry per `POST /v1/support/tickets` the app sent, in order; the test answers each. */
let posts: Answer[];
/** What `GET /v1/support/tickets/mine` answers. */
let mine: ServerTicket[] | "down";
/** Whether the customer has a job under way. */
let hasJob: boolean;
/** The customer's job under way, as `GET /v1/requests/{id}/job` answers it. */
let job: ReturnType<typeof customerJob>;
/** The pro's current jobs, as `GET /v1/pros/me/jobs` answers them. */
let proJobs: ReturnType<typeof proJob>[];

// A ticket as `GET /v1/support/tickets/mine` answers it: no text, since #363.
type ServerTicket = ApiSchema<"MySupportTicketOut">;

const ticket = (overrides: Partial<ServerTicket> = {}): ServerTicket => ({
  id: "0f8fad5b-d9cb-469f-a165-70867728950e",
  topic: "payment",
  job_id: null,
  status: "open",
  created_at: new Date().toISOString(),
  closed_at: null,
  reply_count: 0,
  last_reply_at: null,
  has_unread_reply: false,
  ...overrides,
});

const postCalls = () =>
  fetchMock.mock.calls.filter(
    (call) => callPath(call) === "/v1/support/tickets" && call[1]?.method === "POST",
  );
const created = (id = ticket().id) =>
  jsonResponse(201, { id, status: "open", created_at: new Date().toISOString() });
const offline = (answer: Answer) => answer.reject(new TypeError("Network request failed"));

const field = () => screen.getByTestId("contact-message");
const sendButton = () => screen.getByTestId("contact-send");
const topic = (name: string) => screen.getByRole("radio", { name });
const failure = () => screen.queryByTestId("contact-failure");

function signIn(): void {
  sessionStore.setState({
    ...SIGNED_OUT,
    status: "signedIn",
    user,
    accessToken: "access-1",
    accessTokenExpiresAt: Date.now() + 900_000,
  });
}

const wrapper = ({ children }: { children: ReactNode }) => (
  <SafeAreaProvider initialMetrics={METRICS}>
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  </SafeAreaProvider>
);

async function renderForm() {
  const view = await render(<ContactScreen />, { wrapper });
  // The job list and the person's messages have answered.
  await act(settle);
  return view;
}

async function write(text = MESSAGE, about = "A payment"): Promise<void> {
  await fireEvent.press(topic(about));
  await fireEvent.changeText(field(), text);
}

/** Settles the message the app sent `index`-th, and lets what follows from it happen. */
async function answer(index: number, settleWith: (post: Answer) => void): Promise<void> {
  await waitFor(() => expect(posts.length).toBeGreaterThan(index));
  await act(async () => {
    settleWith(posts[index]!);
    await settle();
  });
}

beforeEach(async () => {
  posts = [];
  mine = [];
  hasJob = false;
  job = JOB;
  proJobs = [];
  mockParams = {};
  fetchMock = installFetchMock();
  fetchMock.mockImplementation(async (...call) => {
    const path = callPath(call);
    if (path === "/v1/support/tickets" && call[1]?.method === "POST") {
      const post = deferred<Response>();
      posts.push(post);
      return post.promise;
    }
    if (path === "/v1/support/tickets/mine") {
      return mine === "down"
        ? errorResponse(503, "unavailable")
        : jsonResponse(200, { items: mine, next_cursor: null });
    }
    if (path === "/v1/requests") {
      const items = hasJob ? [{ id: REQUEST_ID, status: "accepted" }] : [];
      return jsonResponse(200, { items, next_cursor: null });
    }
    if (path === `/v1/requests/${REQUEST_ID}/job`) return jsonResponse(200, job);
    if (path === `/v1/requests/${REQUEST_ID}`) {
      return jsonResponse(200, { id: REQUEST_ID, public_code: REQUEST_CODE });
    }
    if (path === "/v1/pros/me/jobs")
      return jsonResponse(200, { items: proJobs, next_cursor: null });
    if (path === "/v1/auth/logout") return jsonResponse(204);
    return errorResponse(404, "not_found");
  });
  resetSecureStore();
  forgetForm();
  // Nothing in the cache expires: a garbage-collection timer would outlive the test.
  client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity, retry: false } } });
  attachQueryClient(client);
  await i18n.changeLanguage("en");
  signIn();
});

afterEach(async () => {
  // No request is left without an answer: its timeout would keep the test run alive.
  await act(async () => {
    posts.forEach((post) => post.resolve(errorResponse(500, "internal_error")));
    await settle();
  });
  await i18n.changeLanguage("en");
});

describe("Talk to John: the form", () => {
  it("offers the six topics as radios and waits for a topic and some text before Send", async () => {
    await renderForm();

    expect(screen.getByRole("header", { name: "Talk to John" })).toBeOnTheScreen();
    expect(screen.getAllByRole("radio").map((chip) => chip.props.accessibilityLabel)).toEqual([
      "My account",
      "A payment",
      "A job",
      "Safety",
      "The app",
      "Something else",
    ]);
    expect(sendButton()).toBeDisabled();

    await fireEvent.changeText(field(), "Hello");
    expect(sendButton()).toBeDisabled(); // no topic yet

    await fireEvent.press(topic("Safety"));
    expect(topic("Safety")).toBeChecked();
    expect(sendButton()).toBeEnabled();

    await fireEvent.changeText(field(), "   \n ");
    expect(sendButton()).toBeDisabled(); // only spaces
  });

  it("counts near the limit, and past it says by how much without cutting the text", async () => {
    await renderForm();
    await fireEvent.press(topic("The app"));

    await fireEvent.changeText(field(), "a".repeat(1700));
    expect(screen.queryByText(/\/ 2,000/)).toBeNull();

    await fireEvent.changeText(field(), "a".repeat(1900));
    expect(screen.getByText("1,900 / 2,000")).toBeOnTheScreen();
    expect(sendButton()).toBeEnabled();

    await fireEvent.changeText(field(), "a".repeat(MESSAGE_MAX + 1));
    expect(screen.getByText("Your message is 1 character too long.")).toBeOnTheScreen();
    expect(sendButton()).toBeDisabled();

    const long = "a".repeat(MESSAGE_MAX + 250);
    await fireEvent.changeText(field(), long);
    expect(screen.getByText("Your message is 250 characters too long.")).toBeOnTheScreen();
    expect(field().props.value).toBe(long);
    expect(field().props.maxLength).toBeUndefined();
    expect(postCalls()).toHaveLength(0);
  });

  it("asks about a job only when the person has one", async () => {
    await renderForm();
    expect(screen.queryByTestId("contact-jobs")).toBeNull();
  });

  it("offers the job under way, not chosen until the person says so", async () => {
    hasJob = true;
    await renderForm();

    expect(topic("Not about a job")).toBeChecked();
    expect(topic("My job with Dan K.")).not.toBeChecked();

    await fireEvent.press(topic("My job with Dan K."));
    expect(topic("My job with Dan K.")).toBeChecked();
  });

  // #592: a deleted account comes with no name and the flag.
  it("names the job of a deleted pro with 'Deleted user', in Spanish too", async () => {
    hasJob = true;
    job = customerJob({
      status: "in_progress",
      pro: { ...JOB.pro, name: null, pro_deleted: true },
    });
    await renderForm();
    expect(topic("My job with Deleted user")).toBeOnTheScreen();

    await act(() => i18n.changeLanguage("es"));
    expect(topic("Mi trabajo con Usuario eliminado")).toBeOnTheScreen();
  });

  it("names a pro's job for a deleted customer with 'Deleted user'; a false flag keeps the name", async () => {
    sessionStore.setState({ user: { ...user, role: "pro" } });
    proJobs = [
      proJob({ id: "1b4e28ba-2fa1-41d2-883f-0016d3cca427", customer_first_name: "Ana" }),
      proJob({ customer_first_name: null, customer_deleted: true }),
    ];
    await renderForm();

    expect(topic("My job for Ana")).toBeOnTheScreen();
    expect(topic("My job for Deleted user")).toBeOnTheScreen();
  });

  it("opened about a request (Contact support on its job): its job is chosen, with the code", async () => {
    // The banner follows no job (another request's, say): the job still comes from the request.
    mockParams = { request: REQUEST_ID };
    await renderForm();

    const job = topic("My job with Dan K.");
    expect(job).toBeChecked();
    expect(job.props.accessibilityHint).toBe(`Request ${REQUEST_CODE}`);
    expect(screen.getByText(`Request ${REQUEST_CODE}`)).toBeOnTheScreen();
    expect(topic("Not about a job")).not.toBeChecked();

    await write();
    await fireEvent.press(sendButton());
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(callBody(postCalls()[0]!)).toMatchObject({ job_id: JOB.id });
  });

  it("opened about the banner's own job, offers it once; a choice made after it stands", async () => {
    hasJob = true;
    mockParams = { request: REQUEST_ID };
    await renderForm();

    expect(screen.getAllByRole("radio", { name: "My job with Dan K." })).toHaveLength(1);
    expect(topic("My job with Dan K.")).toBeChecked();

    await fireEvent.press(topic("Not about a job"));
    await act(settle);
    expect(topic("Not about a job")).toBeChecked();
  });

  it("from Help, chooses no job and shows no code", async () => {
    hasJob = true;
    await renderForm();

    expect(topic("Not about a job")).toBeChecked();
    expect(screen.queryByText(`Request ${REQUEST_CODE}`)).toBeNull();
    expect(
      fetchMock.mock.calls.some((call) => callPath(call) === `/v1/requests/${REQUEST_ID}`),
    ).toBe(false);
  });

  it("shows the request's code in Spanish", async () => {
    await i18n.changeLanguage("es");
    mockParams = { request: REQUEST_ID };
    await renderForm();

    expect(screen.getByText(`Solicitud ${REQUEST_CODE}`)).toBeOnTheScreen();
    expect(screen.getByRole("radio", { name: "Mi trabajo con Dan K." })).toBeChecked();
  });

  // #592 on #661's path: the job screen's Contact support of a job whose pro deleted the account.
  it("the job opened about a deleted pro reads 'My job with Deleted user'", async () => {
    job = customerJob({
      status: "in_progress",
      pro: { ...JOB.pro, name: null, pro_deleted: true },
    });
    mockParams = { request: REQUEST_ID };
    await renderForm();

    const about = topic("My job with Deleted user");
    expect(about).toBeChecked();
    expect(about.props.accessibilityHint).toBe(`Request ${REQUEST_CODE}`);
    expect(screen.queryByRole("radio", { name: /Dan|My job$/ })).toBeNull();

    await act(() => i18n.changeLanguage("es"));
    expect(topic("Mi trabajo con Usuario eliminado")).toBeChecked();
  });

  it("reads in Spanish", async () => {
    await i18n.changeLanguage("es");
    mine = [ticket({ status: "in_progress" })];
    await renderForm();

    expect(screen.getByRole("header", { name: "Habla con John" })).toBeOnTheScreen();
    expect(topic("Un pago")).toBeOnTheScreen();
    expect(screen.getByRole("button", { name: "Enviar mensaje" })).toBeDisabled();
    expect(screen.getByRole("header", { name: "Tus mensajes" })).toBeOnTheScreen();
    expect(screen.getByTestId(`contact-ticket-${ticket().id}`)).toHaveTextContent(
      "Un pagoHoyEn curso",
    );
  });
});

describe("Talk to John: sending", () => {
  it("sends the message as typed, once, then confirms and lists it", async () => {
    await renderForm();
    await write();

    await fireEvent.press(sendButton());

    await waitFor(() => expect(posts).toHaveLength(1));
    expect(sendButton()).toBeBusy();
    const body = callBody(postCalls()[0]!) as Record<string, unknown>;
    expect(body).toMatchObject({
      topic: "payment",
      message: MESSAGE, // spaces and all
      job_id: null,
      platform: expect.stringMatching(/^(ios|android)$/),
    });
    // The app's version when the build has one (none under Jest); nothing else goes.
    expect(Object.keys(body).sort()).toEqual([
      "app_version",
      "job_id",
      "message",
      "platform",
      "topic",
    ]);

    mine = [ticket()];
    await answer(0, (post) => post.resolve(created()));

    await waitFor(() => expect(screen.getByTestId("contact-sent")).toBeOnTheScreen());
    expect(screen.getByTestId("contact-sent")).toHaveTextContent(/^We got your message/);
    expect(screen.queryByTestId("contact-send")).toBeNull();
    expect(screen.getByRole("header", { name: "Your messages" })).toBeOnTheScreen();
    expect(screen.getByTestId(`contact-ticket-${ticket().id}`)).toHaveTextContent(
      "A paymentTodayOpen",
    );
    expect(postCalls()).toHaveLength(1);

    // Another message starts from an empty form.
    await fireEvent.press(screen.getByRole("button", { name: "New message" }));
    expect(field().props.value).toBe("");
    expect(sendButton()).toBeDisabled();
  });

  it("sends the chosen job with the message", async () => {
    hasJob = true;
    await renderForm();
    await write();
    await fireEvent.press(topic("My job with Dan K."));

    await fireEvent.press(sendButton());

    await waitFor(() => expect(posts).toHaveLength(1));
    expect(callBody(postCalls()[0]!)).toMatchObject({ job_id: JOB.id });
  });

  it("two taps in one frame send one message", async () => {
    const { result } = await renderHook(() => useContactForm([]), { wrapper });
    await act(async () => {
      updateDraft({ topic: "payment", message: MESSAGE });
    });

    await act(async () => {
      result.current.submit();
      result.current.submit();
      await settle();
    });

    expect(postCalls()).toHaveLength(1);
  });

  it("opened again while its message is on its way, the form still waits and sends nothing more", async () => {
    const first = await renderHook(() => useContactForm([]), { wrapper });
    await act(async () => {
      updateDraft({ topic: "payment", message: MESSAGE });
    });
    await act(async () => {
      first.result.current.submit();
      await settle();
    });
    await first.unmount();

    // The draft outlives the screen, and so does the wait for its answer.
    const again = await renderHook(() => useContactForm([]), { wrapper });
    expect(again.result.current.busy).toBe(true);
    await act(async () => {
      again.result.current.submit();
      await settle();
    });
    expect(postCalls()).toHaveLength(1);
    await again.unmount();

    // On the screen: the same draft, Send busy; the answer is then confirmed there.
    await renderForm();
    expect(field().props.value).toBe(MESSAGE);
    expect(sendButton()).toBeBusy();
    mine = [ticket()];
    await answer(0, (post) => post.resolve(created()));
    await waitFor(() => expect(screen.getByTestId("contact-sent")).toBeOnTheScreen());
    expect(postCalls()).toHaveLength(1);
  });

  it("a message that goes after the form was left is no longer a draft; the next visit says so, once", async () => {
    const view = await renderForm();
    await write();
    await fireEvent.press(sendButton());
    await waitFor(() => expect(posts).toHaveLength(1));
    await view.unmount();

    mine = [ticket()];
    await answer(0, (post) => post.resolve(created()));

    const next = await renderForm();
    expect(screen.getByTestId("contact-sent")).toBeOnTheScreen();
    await next.unmount();

    // Seen once: a later visit opens on an empty form.
    await renderForm();
    expect(screen.queryByTestId("contact-sent")).toBeNull();
    expect(field().props.value).toBe("");
    expect(postCalls()).toHaveLength(1);
  });

  it("a message that fails after the form was left is still the draft; the next visit says why", async () => {
    const view = await renderForm();
    await write();
    await fireEvent.press(sendButton());
    await waitFor(() => expect(posts).toHaveLength(1));
    await view.unmount();

    await answer(0, offline);

    await renderForm();
    expect(failure()).toHaveTextContent(/^We couldn't send your message/);
    expect(field().props.value).toBe(MESSAGE);
    expect(sendButton()).toBeEnabled();
  });

  it("a send that got no answer reads the list again: a message that did arrive shows there", async () => {
    await renderForm();
    await write();
    await fireEvent.press(sendButton());
    await waitFor(() => expect(posts).toHaveLength(1));

    mine = [ticket()]; // it reached the server; only the answer was lost
    await answer(0, offline);

    await waitFor(() =>
      expect(screen.getByTestId(`contact-ticket-${ticket().id}`)).toBeOnTheScreen(),
    );
    expect(failure()).toBeOnTheScreen();
    expect(field().props.value).toBe(MESSAGE);
  });

  it("offline, keeps the draft, says so calmly and sends again on Try again", async () => {
    await renderForm();
    await write();
    await fireEvent.press(sendButton());

    await answer(0, offline);

    await waitFor(() => expect(failure()).toBeOnTheScreen());
    expect(failure()).toHaveTextContent(
      "We couldn't send your messageIt's still here. Check your connection, then try again.",
    );
    expect(field().props.value).toBe(MESSAGE);
    expect(topic("A payment")).toBeChecked();
    expect(postCalls()).toHaveLength(1); // nothing retried by itself

    await fireEvent.press(screen.getByRole("button", { name: "Try again" }));
    await answer(1, (post) => post.resolve(created()));

    await waitFor(() => expect(screen.getByTestId("contact-sent")).toBeOnTheScreen());
    expect(callBody(postCalls()[1]!)).toMatchObject({ message: MESSAGE });
  });

  it("refused for sending too many, asks to try later and does not try again by itself", async () => {
    await renderForm();
    await write();
    await fireEvent.press(sendButton());

    await answer(0, (post) => post.resolve(errorResponse(429, "rate_limited")));

    await waitFor(() => expect(failure()).toBeOnTheScreen());
    expect(failure()).toHaveTextContent(
      "You've sent several messages recentlyYour message is still here. Please try again later.",
    );
    expect(field().props.value).toBe(MESSAGE);
    expect(screen.getByRole("button", { name: "Send message" })).toBeEnabled();
    await act(settle);
    expect(postCalls()).toHaveLength(1);
  });

  it("drops a job the server refuses and says so; the message goes without it", async () => {
    hasJob = true;
    await renderForm();
    await write();
    await fireEvent.press(topic("My job with Dan K."));
    await fireEvent.press(sendButton());

    await answer(0, (post) => post.resolve(errorResponse(422, "invalid_job")));

    await waitFor(() => expect(failure()).toBeOnTheScreen());
    expect(failure()).toHaveTextContent(
      "We removed the job from your messageThat job can't be attached anymore. You can send your message without it.",
    );
    expect(topic("Not about a job")).toBeChecked();
    expect(field().props.value).toBe(MESSAGE);

    await fireEvent.press(sendButton());
    await waitFor(() => expect(posts).toHaveLength(2));
    expect(callBody(postCalls()[1]!)).toMatchObject({ job_id: null, message: MESSAGE });
  });

  it("any other refusal keeps the draft too", async () => {
    await renderForm();
    await write();
    await fireEvent.press(sendButton());

    await answer(0, (post) => post.resolve(errorResponse(500, "internal_error")));

    await waitFor(() => expect(failure()).toBeOnTheScreen());
    expect(failure()).toHaveTextContent(
      "We couldn't send your messageIt's still here. Try again in a moment.",
    );
    expect(field().props.value).toBe(MESSAGE);
  });
});

describe("Talk to John: the person's messages", () => {
  it("lists them with their status", async () => {
    mine = [
      ticket({ id: "a", topic: "job", status: "open" }),
      ticket({ id: "b", topic: "account", status: "in_progress" }),
      ticket({ id: "c", topic: "other", status: "closed" }),
    ];
    await renderForm();

    expect(screen.getByTestId("contact-ticket-a")).toHaveTextContent("A jobTodayOpen");
    expect(screen.getByTestId("contact-ticket-b")).toHaveTextContent("My accountTodayIn progress");
    expect(screen.getByTestId("contact-ticket-c")).toHaveTextContent("Something elseTodayClosed");
  });

  it("shows nothing while there are none", async () => {
    await renderForm();
    expect(screen.queryByText("Your messages")).toBeNull();
  });

  it("offers to load them again when the list failed", async () => {
    mine = "down";
    await renderForm();

    expect(screen.getByTestId("contact-mine-error")).toHaveTextContent(
      /^We couldn't load your messages/,
    );
    mine = [ticket()];
    await fireEvent.press(screen.getByTestId("contact-mine-retry"));

    await waitFor(() =>
      expect(screen.getByTestId(`contact-ticket-${ticket().id}`)).toBeOnTheScreen(),
    );
  });
});

describe("Talk to John: a message that went before the list came", () => {
  const row = () => screen.queryByTestId(`contact-ticket-${ticket().id}`);

  /** Holds back the first `count` reads of the list for the test to answer; the rest answer as usual. */
  function holdMine(count: number): Answer[] {
    const held: Answer[] = [];
    const usual = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((...call) => {
      if (callPath(call) === "/v1/support/tickets/mine" && held.length < count) {
        const read = deferred<Response>();
        held.push(read);
        return read.promise;
      }
      return usual(...call);
    });
    return held;
  }

  // Gatekeeper probe 1, PR #379 round 1.
  it("shows it although the first read of the list lands after it, with its older empty page", async () => {
    const held = holdMine(1);
    await renderForm();
    await write();
    await fireEvent.press(sendButton());
    mine = [ticket()];
    await answer(0, (post) => post.resolve(created()));

    await waitFor(() => expect(screen.getByTestId("contact-sent")).toBeOnTheScreen());
    // At once, with no page yet: what the list shows of it, and no text.
    expect(row()).toHaveTextContent("A paymentTodayOpen");
    // The list is read again from now: the first read, on its way since before, is not joined.
    expect(callsTo(fetchMock, "/v1/support/tickets/mine")).toHaveLength(2);

    await act(async () => {
      held[0]!.resolve(jsonResponse(200, { items: [], next_cursor: null }));
      await settle();
    });
    expect(row()).toBeOnTheScreen();
    expect(screen.getAllByTestId(/^contact-ticket-/)).toHaveLength(1);
  });

  // Gatekeeper probe 2, PR #379 round 1.
  it("shows it when the list cannot be read before or after it went, with the retry", async () => {
    mine = "down";
    await renderForm();
    await write();
    await fireEvent.press(sendButton());
    await answer(0, (post) => post.resolve(created()));
    await waitFor(() => expect(screen.getByTestId("contact-sent")).toBeOnTheScreen());
    await act(settle);

    expect(row()).toHaveTextContent("A paymentTodayOpen");
    expect(screen.getByTestId("contact-mine-error")).toBeOnTheScreen();

    mine = [ticket(), ticket({ id: "a", topic: "job" })];
    await fireEvent.press(screen.getByTestId("contact-mine-retry"));
    await waitFor(() => expect(screen.queryByTestId("contact-mine-error")).toBeNull());
    expect(screen.getAllByTestId(/^contact-ticket-/).map((item) => item.props.testID)).toEqual([
      `contact-ticket-${ticket().id}`,
      "contact-ticket-a",
    ]);
  });

  it("keeps it through a page that does not list it yet; the page that does takes its place", async () => {
    mine = [ticket({ id: "a", topic: "job", status: "closed" })];
    await renderForm();
    await write();
    await fireEvent.press(sendButton());
    // The server has not listed it yet when the list is read again.
    await answer(0, (post) => post.resolve(created()));
    await waitFor(() => expect(callsTo(fetchMock, "/v1/support/tickets/mine")).toHaveLength(2));
    await act(settle);

    expect(row()).toHaveTextContent("A paymentTodayOpen");
    expect(screen.getByTestId("contact-ticket-a")).toBeOnTheScreen();

    mine = [ticket({ status: "in_progress" }), ...mine];
    await act(async () => {
      await client.invalidateQueries();
      await settle();
    });
    expect(row()).toHaveTextContent("A paymentTodayIn progress");
    expect(screen.getAllByTestId(/^contact-ticket-/)).toHaveLength(2);
  });
});

describe("Talk to John: privacy", () => {
  it("keeps the message out of every log, on success and on failure", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((method) =>
      jest.spyOn(console, method).mockImplementation(),
    );
    try {
      await renderForm();
      await write();
      await fireEvent.press(sendButton());
      await answer(0, offline);
      await waitFor(() => expect(failure()).toBeOnTheScreen());
      await fireEvent.press(screen.getByRole("button", { name: "Try again" }));
      await answer(1, (post) => post.resolve(errorResponse(500, "internal_error")));
      await waitFor(() => expect(failure()).toBeOnTheScreen());
      await fireEvent.press(screen.getByRole("button", { name: "Try again" }));
      mine = [ticket()];
      await answer(2, (post) => post.resolve(created()));
      await waitFor(() => expect(screen.getByTestId("contact-sent")).toBeOnTheScreen());

      const logged = spies.flatMap((spy) => spy.mock.calls.map((args) => JSON.stringify(args)));
      expect(logged.filter((line) => line.includes("zanahoria"))).toEqual([]);
    } finally {
      spies.forEach((spy) => spy.mockRestore());
    }
  });

  it("keeps no text of the message just sent: not on screen, not in the cache", async () => {
    mine = [ticket({ id: "a" })];
    await renderForm();
    await write();
    await fireEvent.press(sendButton());
    mine = [ticket(), ...mine];
    await answer(0, (post) => post.resolve(created()));
    await waitFor(() => expect(screen.getByTestId("contact-sent")).toBeOnTheScreen());
    await act(settle);

    // On screen: what each is about, its day and its status, and no text.
    expect(screen.getByTestId("contact-ticket-a")).toHaveTextContent("A paymentTodayOpen");
    expect(screen.queryByText(/zanahoria/)).toBeNull();
    // In the cache: the same.
    const cached = client
      .getQueryCache()
      .getAll()
      .map((query) => query.state.data);
    expect(JSON.stringify(cached)).toContain(ticket().id);
    expect(JSON.stringify(cached)).not.toContain("zanahoria");
  });

  it("keeps the message out of every query and mutation key", async () => {
    mine = [ticket()];
    await renderForm();
    await write();
    await fireEvent.press(sendButton());
    await answer(0, (post) => post.resolve(created()));
    await waitFor(() => expect(screen.getByTestId("contact-sent")).toBeOnTheScreen());

    const keys = [
      ...client
        .getQueryCache()
        .getAll()
        .map((query) => query.queryKey),
      ...client
        .getMutationCache()
        .getAll()
        .map((mutation) => mutation.options.mutationKey),
    ];
    expect(keys.length).toBeGreaterThan(0);
    expect(JSON.stringify(keys)).not.toContain("zanahoria");
    // And no mutation carries it: the send is a plain call.
    await act(settle);
    const carried = client
      .getMutationCache()
      .getAll()
      .map((mutation) => mutation.state.variables);
    expect(JSON.stringify(carried)).not.toContain("zanahoria");
  });

  it("keeps the draft while the form is left and comes back, in memory", async () => {
    const view = await renderForm();
    await write();

    await view.unmount();
    await renderForm();

    expect(field().props.value).toBe(MESSAGE);
    expect(topic("A payment")).toBeChecked();
  });

  it("forgets the draft at sign-out", async () => {
    await renderForm();
    await write();

    await act(async () => {
      await logout();
    });

    expect(field().props.value).toBe("");
    expect(topic("A payment")).not.toBeChecked();
  });

  it("an answer that lands after a sign-out leaves the next person's draft alone", async () => {
    await renderForm();
    await write();
    await fireEvent.press(sendButton());
    await waitFor(() => expect(posts).toHaveLength(1));

    await act(async () => {
      await logout();
    });
    signIn();
    await act(async () => {
      updateDraft({ topic: "other", message: "the next person's words" });
    });
    await answer(0, (post) => post.resolve(created()));

    expect(field().props.value).toBe("the next person's words");
    expect(screen.queryByTestId("contact-sent")).toBeNull();
  });
});

describe("sendFailureOf", () => {
  it.each([
    [new NetworkError(false), "offline"],
    [new NetworkError(true), "offline"],
    [new ApiError(429, "rate_limited"), "rateLimited"],
    [new ApiError(422, "invalid_job"), "invalidJob"],
    [new ApiError(422, "validation_error"), "failed"],
    [new ApiError(500, "internal_error"), "failed"],
    [new Error("anything else"), "failed"],
    // A 401 that did not end the session is a refusal like any other, never a dead tap.
    [new ApiError(401, "invalid_token"), "failed"],
    // The session ended: the signed-out handling takes over, the form says nothing.
    [new SessionExpiredError(), null],
  ])("%p reads as %p", (error, reason) => {
    expect(sendFailureOf(error)).toBe(reason);
  });
});
