import "@/i18n";

import { act, screen } from "@testing-library/react-native";

import { apiGet, apiPost, useSession } from "@/api";

import { settle } from "../../../api/__tests__/helpers";
// The route's own files: the layout that guards `/support/...` and the screen it guards here.
import SupportLayout from "../../../app/(app)/support/_layout";

import { chat, chatsPage, navigation, renderWithQuery, routeChats, signedIn } from "./helpers";

jest.mock("@/api", () => jest.requireActual("./helpers").apiMock());
// Where a redirect sends the screen; it draws nothing.
const mockRedirect = jest.fn((_props: { href: string }) => null);
jest.mock("expo-router", () => {
  const { createElement } = jest.requireActual<typeof import("react")>("react");
  const { routerMock } = jest.requireActual<typeof import("./helpers")>("./helpers");
  return {
    ...routerMock,
    Redirect: (props: { href: string }) => mockRedirect(props),
    // The layout's stack, showing the one route under test: `/support/chats`.
    Stack: () =>
      createElement(
        jest.requireActual<typeof import("../../../app/(app)/support/chats/index")>(
          "../../../app/(app)/support/chats/index",
        ).default,
      ),
  };
});
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);
// Reduce Motion on: the loading skeleton's endless pulse would otherwise keep the run busy.
jest.mock("react-native-reanimated", () => ({
  __esModule: true,
  ...jest.requireActual<typeof import("react-native-reanimated")>("react-native-reanimated"),
  useReducedMotion: jest.fn(() => true),
}));

const flush = () => act(async () => settle());

beforeEach(() => {
  jest.clearAllMocks();
  navigation.reset();
  routeChats(jest.mocked(apiGet), new Map([[undefined, chatsPage([chat(1)])]]));
});

afterEach(async () => {
  await flush();
});

describe("/support/chats is a pro's route (#740)", () => {
  it("builds the conversations screen for a pro", async () => {
    jest.mocked(useSession).mockReturnValue(signedIn({ role: "pro" }));
    await renderWithQuery(<SupportLayout />);

    expect(screen.getByTestId("support-chats-screen")).toBeTruthy();
    // The form shows once the list has answered, whenever that is drawn.
    expect(await screen.findByTestId("support-chat-start")).toBeTruthy();
    expect(mockRedirect).not.toHaveBeenCalled();
  });

  it.each(["customer", "admin"] as const)(
    "sends a signed-in %s home: nothing is built or asked",
    async (role) => {
      jest.mocked(useSession).mockReturnValue(signedIn({ role }));
      await renderWithQuery(<SupportLayout />);
      await flush();

      expect(mockRedirect).toHaveBeenCalledWith({ href: "/" });
      expect(screen.queryByTestId("support-chats-screen")).toBeNull();
      expect(apiGet).not.toHaveBeenCalled();
      expect(apiPost).not.toHaveBeenCalled();
    },
  );
});
