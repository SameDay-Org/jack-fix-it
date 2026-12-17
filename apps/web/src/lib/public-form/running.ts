import { useSyncExternalStore } from "react";

const NO_SUBSCRIPTION = () => () => {};

/**
 * False in the server's HTML, true once the component runs in the browser. A public form's Send
 * waits for it: before the script runs, the browser would submit the bare form, and what was
 * typed would be lost (#744). Safe in client components: it reads no setting.
 */
export function useRunning(): boolean {
  return useSyncExternalStore(
    NO_SUBSCRIPTION,
    () => true,
    () => false,
  );
}
