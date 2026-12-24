import "@/i18n";

import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import {
  AccessibilityInfo,
  Platform,
  RefreshControl,
  type RefreshControlProps,
} from "react-native";

import { ApiError, apiGet, apiPost, NetworkError, SessionExpiredError, useSession } from "@/api";
import { dismissToast, toastStore } from "@/components/ui/toast";

import { deferred } from "../../../api/__tests__/helpers";
import type { SupportChat, SupportChatPage } from "../api";
import { SupportChatsScreen } from "../SupportChatsScreen";
import {
  chat,
  chatCursors,
  chatId,
  CHATS,
  chatsPage,
  freezeClock,
  navigation,
  OPEN,
  renderWithQuery,
  routeChats,
  signedIn,
  WAITING,
  type Answers,
} from "./helpers";

jest.mock("@/api", () => jest.requireActual("./helpers").apiMock());
jest.mock("expo-router", () => jest.requireActual("./helpers").routerMock);
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);
// Reduce Motion on: the skeletons' endless pulse would otherwise keep the run busy.
jest.mock("react-native-reanimated", () => ({
  __esModule: true,
  ...jest.requireActual<typeof import("react-native-reanimated")>("react-native-reanimated"),
  useReducedMotion: jest.fn(() => true),
}));

const HIDDEN = { includeHiddenElements: true };
const row = (n: number) => `support-chat-${chatId(n)}`;
const mockApiGet = jest.mocked(apiGet);
const mockApiPost = jest.mocked(apiPost);
const toast = () => toastStore.getState().current;
const field = () => screen.getByTestId("support-chat-subject");
const NOT_STARTED = "The conversation didn't start. Try again.";

let answers: Answers;
let spoken: jest.SpyInstance;
const said = () => spoken.mock.calls.map(([message]) => message as string);

const type = (text: string) => fireEvent.changeText(field(), text);
const start = () =>
  act(async () => {
    await fireEvent.press(screen.getByTestId("support-chat-start-action"));
  });
/** The POST answers with `answer`: a conversation, or an error to reject with. */
const postAnswers = (answer: SupportChat | Error) =>
  mockApiPost.mockImplementation((() =>
    answer instanceof Error
      ? Promise.reject(answer)
      : Promise.resolve(answer)) as unknown as typeof apiPost);

/** The screen with one past conversation and none going: the form is up. */
async function openForm() {
  await renderWithQuery(<SupportChatsScreen />);
  await screen.findByTestId("support-chat-start");
}

beforeEach(() => {
  freezeClock();
  navigation.reset();
  answers = new Map([[undefined, chatsPage([chat(1)])]]);
  jest.mocked(useSession).mockReturnValue(signedIn({ role: "pro" }));
  mockApiGet.mockReset();
  mockApiPost.mockReset();
  routeChats(mockApiGet, answers);
  toastStore.getState().current = null;
  spoken = jest
    .spyOn(AccessibilityInfo, "announceForAccessibilityWithOptions")
    .mockImplementation(() => undefined);
});

afterEach(() => {
  spoken.mockRestore();
  jest.restoreAllMocks();
  dismissToast();
  jest.useRealTimers();
});

describe("starting a conversation", () => {
  it("sends the subject trimmed; the conversation takes the form's place at once, with no second read", async () => {
    postAnswers(WAITING);
    await openForm();
    await type("  Payout question  ");
    await start();

    expect(mockApiPost).toHaveBeenCalledTimes(1);
    expect(mockApiPost).toHaveBeenCalledWith(
      CHATS,
      { subject: "Payout question" },
      { auth: true, generation: 1 },
    );
    expect(
      await screen.findByLabelText("Payout question, Waiting for the team, Today"),
    ).toBeTruthy();
    expect(screen.queryByTestId("support-chat-start")).toBeNull();
    expect(screen.getByTestId(row(1))).toBeTruthy();
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined]);
    expect(said()).toEqual(["Conversation started. Waiting for the team."]);
    expect(toast()).toBeNull();
  });

  it("the keyboard's send starts it too", async () => {
    postAnswers(WAITING);
    await openForm();
    await type("Payout question");
    await act(async () => {
      await fireEvent(field(), "submitEditing");
    });

    expect(mockApiPost).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId(row(0))).toBeTruthy();
  });

  it("while it is on its way the button is busy, and a second tap sends nothing", async () => {
    const answer = deferred<SupportChat>();
    mockApiPost.mockImplementation((() => answer.promise) as unknown as typeof apiPost);
    await openForm();
    await type("Payout question");
    const button = () => screen.getByTestId("support-chat-start-action");
    // Two taps with nothing drawn between them: two awaited presses in one act are microtasks
    // apart, and React Query says a start is pending on a timer. The second tap meets a button not
    // busy yet, and only the form's own lock stops it.
    await act(async () => {
      await fireEvent.press(button());
      await fireEvent.press(button());
    });
    expect(mockApiPost).toHaveBeenCalledTimes(1);

    // The answer is held back, so the busy state stays, however late it is drawn.
    await waitFor(() =>
      expect(button().props.accessibilityState).toMatchObject({ busy: true, disabled: true }),
    );
    // A tap on the busy button sends nothing either.
    await start();
    expect(mockApiPost).toHaveBeenCalledTimes(1);

    await act(async () => answer.resolve(WAITING));
    expect(await screen.findByTestId(row(0))).toBeTruthy();
    expect(mockApiPost).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["", "nothing typed"],
    ["   ", "only spaces"],
  ])("with %j (%s) it asks for a subject under the field and sends nothing", async (text) => {
    await openForm();
    if (text) await type(text);
    await start();

    expect(screen.getByText("Write a subject first.")).toBeTruthy();
    expect(mockApiPost).not.toHaveBeenCalled();
    // Typing takes the line away.
    await type("P");
    expect(screen.queryByText("Write a subject first.")).toBeNull();
  });

  it.each([
    ["ios", 1],
    ["android", 0],
  ] as const)(
    "%s: the line under the field is spoken once (VoiceOver is told, Android reads a live region)",
    async (os, times) => {
      jest.replaceProperty(Platform, "OS", os);
      await openForm();
      await start();

      const line = screen.getByText("Write a subject first.");
      expect(line.props.accessibilityLiveRegion).toBe("polite");
      expect(said().filter((message) => message === "Write a subject first.")).toHaveLength(times);
    },
  );

  it("the counter shows near the limit, and the field takes no more than the API does", async () => {
    await openForm();
    expect(field().props.maxLength).toBe(80);
    await type("a".repeat(71));
    expect(screen.queryByTestId("support-chat-subject-counter")).toBeNull();
    await type("a".repeat(72));
    expect(screen.getByTestId("support-chat-subject-counter")).toHaveTextContent("72 / 80");
    await type("a".repeat(80));
    expect(screen.getByTestId("support-chat-subject-counter")).toHaveTextContent("80 / 80");
  });
});

describe("a start the API refuses", () => {
  it("a subject it does not take (422) is said under the field, and the subject stays", async () => {
    postAnswers(new ApiError(422, "validation_error"));
    await openForm();
    await type("Payout question");
    await start();

    expect(
      await screen.findByText("That subject can't be used. Write it in plain words."),
    ).toBeTruthy();
    expect(field().props.value).toBe("Payout question");
    expect(toast()).toBeNull();
    // Nothing could have been written: the list is not asked again.
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined]);
  });

  it("too many starts (429) is a toast, and the subject stays", async () => {
    postAnswers(new ApiError(429, "rate_limited"));
    await openForm();
    await type("Payout question");
    await start();

    await waitFor(() =>
      expect(toast()).toMatchObject({
        message: "You've started several conversations recently. Try again later.",
        tone: "danger",
      }),
    );
    expect(field().props.value).toBe("Payout question");
    expect(screen.getByTestId("support-chat-start")).toBeTruthy();
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined]);
  });

  it("after a start that failed, Start sends again: the form is not left locked", async () => {
    postAnswers(new ApiError(429, "rate_limited"));
    await openForm();
    await type("Payout question");
    await start();
    await waitFor(() => expect(toast()).not.toBeNull());

    postAnswers(WAITING);
    await start();

    expect(mockApiPost).toHaveBeenCalledTimes(2);
    expect(
      await screen.findByLabelText("Payout question, Waiting for the team, Today"),
    ).toBeTruthy();
  });

  it("anything else is a toast that names nothing of the API's", async () => {
    postAnswers(new ApiError(500, "internal_error"));
    await openForm();
    await type("Payout question");
    await start();

    await waitFor(() => expect(toast()).toMatchObject({ message: NOT_STARTED, tone: "danger" }));
    expect(field().props.value).toBe("Payout question");
  });
});

describe("a start that ends with its session", () => {
  it("still on its way at the sign-out: nothing is said to whoever is here now", async () => {
    postAnswers(new SessionExpiredError("superseded"));
    await openForm();
    await type("Payout question");
    await start();

    expect(mockApiPost).toHaveBeenCalledTimes(1);
    expect(toast()).toBeNull();
    expect(said()).toEqual([]);
    // Not taken for a start that may have gone through: the list is not read for it.
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined]);
  });

  it("no answer, then the list read is dropped with the session: the request's old error is not said either", async () => {
    postAnswers(new NetworkError(true, new Error("timeout")));
    await openForm();
    await type("Payout question");
    answers.set(undefined, new SessionExpiredError("superseded"));
    await start();

    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined]);
    expect(toast()).toBeNull();
    expect(said()).toEqual([]);
  });
});

describe("a start that may have gone through", () => {
  it("no answer in time, and the list shows the conversation it wrote: that one takes the form's place, with no error", async () => {
    postAnswers(new NetworkError(true, new Error("timeout")));
    await openForm();
    await type("Payout question");
    // The API wrote the conversation and was still busy when the app stopped waiting.
    answers.set(undefined, chatsPage([WAITING, chat(1)]));
    await start();

    expect(
      await screen.findByLabelText("Payout question, Waiting for the team, Today"),
    ).toBeTruthy();
    expect(screen.queryByTestId("support-chat-start")).toBeNull();
    expect(toast()).toBeNull();
    // One start, then one read of the first page: never a second start.
    expect(mockApiPost).toHaveBeenCalledTimes(1);
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined]);
    // What is going is read out as it stands, not claimed as just started.
    expect(said()).toEqual(["Payout question, Waiting for the team, Today"]);
  });

  it("no answer, and the list shows nothing going: it did not start, and the subject stays", async () => {
    postAnswers(new NetworkError(true, new Error("timeout")));
    await openForm();
    await type("Payout question");
    await start();

    await waitFor(() => expect(toast()).toMatchObject({ message: NOT_STARTED, tone: "danger" }));
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined]);
    expect(screen.getByTestId("support-chat-start")).toBeTruthy();
    expect(field().props.value).toBe("Payout question");
    expect(said()).toEqual([]);
  });

  it("no answer, and the list out of reach too: says there is no connection, keeps the rows and the subject", async () => {
    postAnswers(new NetworkError(false, new Error("down")));
    await openForm();
    await type("Payout question");
    answers.set(undefined, new NetworkError(false, new Error("down")));
    await start();

    await waitFor(() =>
      expect(toast()).toMatchObject({
        message: "No connection. Check it and try again.",
        tone: "danger",
      }),
    );
    expect(screen.getByTestId(row(1))).toBeTruthy();
    expect(field().props.value).toBe("Payout question");
  });

  it("one going already (409): the list is read again and shows it, and nothing else is said", async () => {
    postAnswers(new ApiError(409, "support_chat_active"));
    await openForm();
    await type("Another question");
    // Started on another phone, and the team has answered since.
    answers.set(undefined, chatsPage([OPEN, chat(1)]));
    await start();

    expect(
      await screen.findByLabelText("Payout question, Open, Today, 2 unread messages"),
    ).toBeTruthy();
    expect(screen.queryByTestId("support-chat-start")).toBeNull();
    expect(toast()).toBeNull();
    expect(said()).toEqual(["Payout question, Open, Today, 2 unread messages"]);
  });

  it("a 409 with nothing going any more (the team closed it meanwhile): it did not start, the pro can try again", async () => {
    postAnswers(new ApiError(409, "support_chat_active"));
    await openForm();
    await type("Payout question");
    await start();

    await waitFor(() => expect(toast()).toMatchObject({ message: NOT_STARTED, tone: "danger" }));
    expect(screen.getByTestId("support-chat-start")).toBeTruthy();
  });

  it("a read already under way is dropped: its older answer cannot hide the conversation", async () => {
    postAnswers(new NetworkError(true, new Error("timeout")));
    await openForm();
    await type("Payout question");
    // A pull whose read left before the start wrote anything, and answers late.
    const old = deferred<SupportChatPage>();
    mockApiGet.mockImplementationOnce((() => old.promise) as unknown as typeof apiGet);
    await act(async () => {
      const control = RefreshControl as unknown as {
        latestRef: { props: RefreshControlProps } | null;
      };
      control.latestRef?.props.onRefresh?.();
    });
    answers.set(undefined, chatsPage([WAITING, chat(1)]));
    await start();
    expect(await screen.findByTestId(row(0))).toBeTruthy();

    await act(async () => old.resolve(chatsPage([chat(1)])));

    expect(screen.getByTestId(row(0), HIDDEN)).toBeTruthy();
    expect(screen.queryByTestId("support-chat-start")).toBeNull();
    // The pull that was dropped failed nothing: no toast for it.
    expect(toast()).toBeNull();
    expect(chatCursors(mockApiGet)).toStrictEqual([undefined, undefined, undefined]);
  });
});
