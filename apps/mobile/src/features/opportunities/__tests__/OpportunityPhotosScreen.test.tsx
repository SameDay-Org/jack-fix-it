import "@/i18n";

import type { QueryClient } from "@tanstack/react-query";
import { fireEvent, screen } from "@testing-library/react-native";
import { router } from "expo-router";
import { Dimensions } from "react-native";

import { apiGet } from "@/api";

import { OpportunityPhotosScreen } from "../OpportunityPhotosScreen";
import { opportunityQueryKey, type OpportunityDetail } from "../useOpportunity";
import {
  detail,
  DISPATCH_ID,
  freezeClock,
  mediaItem,
  minutesFromNow,
  navigation,
  newQueryClient,
  renderWithQuery,
  VIDEO,
} from "./helpers";

jest.mock("@/api", () => ({
  ...jest.requireActual("../../../api/errors"),
  apiGet: jest.fn(),
}));
jest.mock("expo-router", () => jest.requireActual("./helpers").routerMock);
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

const HIDDEN = { includeHiddenElements: true };
const { width } = Dimensions.get("window");
// Two photos with a video between them: the video stays a tile on the request.
const REQUEST = detail({
  media: [mediaItem(1), VIDEO, mediaItem(2)],
});

/** Opens the photos at `index` over the request the screen under them holds. */
async function open(
  held: OpportunityDetail | null = REQUEST,
  index?: string,
): Promise<QueryClient> {
  navigation.setParams(index === undefined ? { id: DISPATCH_ID } : { id: DISPATCH_ID, index });
  const client = newQueryClient();
  if (held) client.setQueryData(opportunityQueryKey(DISPATCH_ID), held);
  await renderWithQuery(<OpportunityPhotosScreen />, client);
  return client;
}

beforeEach(() => {
  freezeClock();
  navigation.reset();
  jest.mocked(apiGet).mockReset().mockResolvedValue(REQUEST);
  jest.mocked(router.back).mockClear();
});

afterEach(() => jest.useRealTimers());

describe("OpportunityPhotosScreen (#2)", () => {
  it("shows the request's photos, not its videos, one per page, from the one tapped", async () => {
    await open(REQUEST, "1");

    expect(screen.getByRole("image", { name: "Photo 1 of 2" })).toBeTruthy();
    expect(screen.getByRole("image", { name: "Photo 2 of 2" })).toBeTruthy();
    expect(screen.queryByTestId("opportunity-photos-page-2")).toBeNull();
    expect(screen.getByTestId("opportunity-photos-page-1-image", HIDDEN).props.source).toEqual({
      uri: mediaItem(2).url,
    });
    expect(screen.getByTestId("opportunity-photos-page-0-image", HIDDEN).props.resizeMode).toBe(
      "contain",
    );
    expect(screen.getByTestId("opportunity-photos-pages").props.contentOffset).toEqual({
      x: width,
      y: 0,
    });
    expect(screen.getByTestId("opportunity-photos-count", HIDDEN).props.children).toBe("2 of 2");
    // Read from the screen underneath: nothing is asked for.
    expect(apiGet).not.toHaveBeenCalled();
  });

  it("closes back to the request", async () => {
    await open();

    await fireEvent.press(screen.getByRole("button", { name: "Close photos" }));

    expect(router.back).toHaveBeenCalledTimes(1);
  });

  it("one photo shows no count", async () => {
    await open(detail({ media: [mediaItem(1)] }));

    expect(screen.getByRole("image", { name: "Photo 1 of 1" })).toBeTruthy();
    expect(screen.queryByTestId("opportunity-photos-count", HIDDEN)).toBeNull();
  });

  it("an expired photo shows the quiet frame, never a broken image", async () => {
    await open(detail({ media: [mediaItem(1, { expires_at: minutesFromNow(-1) })] }));

    expect(screen.queryByTestId("opportunity-photos-page-0-image", HIDDEN)).toBeNull();
    expect(screen.getByTestId("opportunity-photos-page-0-frame", HIDDEN)).toBeTruthy();
  });

  it.each([
    ["no request on screen", null],
    ["a request with only a video", detail({ media: [VIDEO] })],
  ])("closes at once with %s", async (_, held) => {
    await open(held);

    expect(router.back).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("opportunity-photos-screen")).toBeNull();
  });
});
