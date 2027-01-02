import { unstable_isUnrecognizedActionError, unstable_rethrow } from "next/navigation";

/**
 * An action of the ticket's whose answer may not reach the browser (#985): its own connection
 * dropped, or the panel's server failed. The action's promise is then rejected, and React would hand
 * that to the panel's error page: the ticket would go, with a reply being written. This one answers
 * with what `lost` makes of it instead. `maybe` is false when it is sure that nothing was done: the
 * page is older than the last deploy, which does not know its action.
 */
export const orLost =
  <State>(
    action: (previous: State, form: FormData) => Promise<State>,
    lost: (maybe: boolean) => State,
  ) =>
  async (previous: State, form: FormData): Promise<State> => {
    try {
      return await action(previous, form);
    } catch (failure) {
      unstable_rethrow(failure); // the answer is another page: the sign-in
      return lost(!unstable_isUnrecognizedActionError(failure));
    }
  };
