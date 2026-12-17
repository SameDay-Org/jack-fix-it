import { act, renderHook } from "@testing-library/react-native";
import { openBrowserAsync, type WebBrowserResult } from "expo-web-browser";

import { dismissToast, toastStore } from "@/components/ui/toast";
import i18n from "@/i18n";

import { useOpenLegalPage } from "../useOpenLegalPage";

// The root mock, the instance this suite drives (see __mocks__/expo-web-browser.ts).
jest.mock("expo-web-browser");

const open = async () => (await renderHook(() => useOpenLegalPage())).result.current;

beforeEach(() => {
  jest.mocked(openBrowserAsync).mockClear();
});

afterEach(async () => {
  dismissToast();
  await i18n.changeLanguage("en");
});

describe("useOpenLegalPage", () => {
  it("opens the page in the in-app browser, in the language on screen", async () => {
    const openPage = await open();

    await act(() => openPage("terms"));
    expect(openBrowserAsync).toHaveBeenLastCalledWith("https://johngotit.com/terms");

    await i18n.changeLanguage("es");
    await act(() => openPage("privacy"));
    expect(openBrowserAsync).toHaveBeenLastCalledWith("https://johngotit.com/es/privacy");
    expect(openBrowserAsync).toHaveBeenCalledTimes(2);
  });

  it("a browser that does not open shows the toast and the next press tries again", async () => {
    jest
      .mocked(openBrowserAsync)
      .mockRejectedValueOnce(new Error("No matching browser activity found"));
    const logs = ["error", "warn", "log"] as const;
    const spies = logs.map((level) =>
      jest.spyOn(console, level).mockImplementation(() => undefined),
    );
    const openPage = await open();

    await act(() => openPage("terms"));

    for (const spy of spies) {
      expect(spy).not.toHaveBeenCalled();
      spy.mockRestore();
    }

    expect(toastStore.getState().current).toEqual(
      expect.objectContaining({ message: "We couldn't open the page. Try again.", tone: "danger" }),
    );
    expect(JSON.stringify(toastStore.getState())).not.toContain("No matching browser");

    await act(() => openPage("terms"));
    expect(openBrowserAsync).toHaveBeenCalledTimes(2);
  });

  it("a press while one is opening opens nothing more", async () => {
    let settle: (result: WebBrowserResult) => void = () => undefined;
    jest.mocked(openBrowserAsync).mockReturnValueOnce(
      new Promise<WebBrowserResult>((resolve) => {
        settle = resolve;
      }),
    );
    const openPage = await open();

    let first: Promise<void> = Promise.resolve();
    await act(async () => {
      first = openPage("terms");
      await openPage("terms");
      await openPage("privacy");
    });
    expect(openBrowserAsync).toHaveBeenCalledTimes(1);

    await act(async () => {
      settle({ type: "opened" } as WebBrowserResult);
      await first;
    });
    await act(() => openPage("privacy"));
    expect(openBrowserAsync).toHaveBeenCalledTimes(2);
    expect(openBrowserAsync).toHaveBeenLastCalledWith("https://johngotit.com/privacy");
  });
});
