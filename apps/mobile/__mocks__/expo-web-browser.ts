// Manual Jest mock, applied to every suite (root __mocks__): the browser session "opens" and the
// pro closes it at once; a test reads the url and the return link off `openAuthSessionAsync`, and
// answers as the return page would with `mockResolvedValueOnce({ type: "success", url })`.
// `dismissAuthSession` only records that the app closed the session. `openBrowserAsync` opens a
// page as Android does, resolving at once; a test makes it fail with `mockRejectedValueOnce`.
import type {
  AuthSessionOpenOptions,
  WebBrowserAuthSessionResult,
  WebBrowserOpenOptions,
  WebBrowserResult,
} from "expo-web-browser";

export const openAuthSessionAsync = jest.fn(
  async (
    _url: string,
    _redirectUrl?: string | null,
    _options?: AuthSessionOpenOptions,
  ): Promise<WebBrowserAuthSessionResult> => ({ type: "cancel" }) as WebBrowserAuthSessionResult,
);

export const dismissAuthSession = jest.fn((): void => undefined);

export const openBrowserAsync = jest.fn(
  async (_url: string, _options?: WebBrowserOpenOptions): Promise<WebBrowserResult> =>
    ({ type: "opened" }) as WebBrowserResult,
);
