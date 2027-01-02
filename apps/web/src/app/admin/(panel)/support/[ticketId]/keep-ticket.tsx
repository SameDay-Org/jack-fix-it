"use client";

import {
  createContext,
  Fragment,
  type ReactNode,
  useCallback,
  useContext,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import type { ReplyEmailStatus, Since } from "../tickets";

type OnScreen = {
  /** The ticket on screen is an older one: it could not be read again. */
  kept: boolean;
  /** That ticket, as the page drew it: another one each time that it is read. */
  reading: ReactNode;
  since: Since;
  tell: (news: Since) => void;
};

const TicketOnScreen = createContext<OnScreen>({
  kept: false,
  reading: null,
  since: {},
  tell: () => {},
});

export const useTicketOnScreen = () => useContext(TicketOnScreen);

/**
 * The ticket as it was last read, kept while it cannot be read again (#985): a reply being written
 * and what the status control says are in it, and would go with it. What says that it could not be
 * read stands above it then and stays in view, so nobody takes it for the ticket of now.
 *
 * An action cannot avoid this by not asking for the page: Next draws it again with the answer of
 * any action that renews the session, since that sets cookies. That is the first press after some
 * fifteen minutes on a page, long enough to write a reply.
 *
 * The ticket it keeps may be older than a change that was just saved, so it goes with what the
 * answers said since (`useTell`): the status control shows that, `AsRead` leaves out what depends
 * on the status, and `useEmailOf` gives what became of each reply's email. A reply that was stored
 * meanwhile is not in its thread, and only the form speaks of it. A ticket that is read always wins
 * over all of it.
 *
 * Only while nothing says that the reader may not read it. A ticket that is gone, a read that is
 * refused, and a list of what the reader may do that is without support are all drawn without this,
 * so it goes with all it holds. An action that is refused to the reader ends it as well (`denied`),
 * also a ticket that was just read and before any other read, until one newer than that refusal
 * succeeds. The page gives it a `key` of the staff member and the ticket, so it never shows one
 * person what another was writing.
 */
export function KeepTicket({
  notRead,
  children,
}: {
  /** What to say of a ticket that could not be read, or is not to be shown. */
  notRead: ReactNode;
  /** The ticket; none when it could not be read. */
  children?: ReactNode;
}) {
  const read = children !== undefined;
  const [{ reading, since }, setLast] = useState<{ reading: ReactNode; since: Since }>({
    reading: null,
    since: {},
  });
  if (read && children !== reading) setLast({ reading: children, since: {} });
  const tell = useCallback(
    (news: Since) =>
      setLast(({ reading, since }) => {
        const emails = { ...since.emails, ...news.emails };
        return { reading, since: { ...since, ...news, emails } };
      }),
    [],
  );
  return (
    <TicketOnScreen value={{ kept: !read, reading, since, tell }}>
      {read && !since.denied ? null : (
        // Under the panel's bar, on a strip of the page's own colour. What takes the focus is scrolled
        // to below both, with room for the three lines it has on the narrowest phone.
        <div className="sticky top-14 z-10 -my-2 bg-panel-canvas py-2 [html:has(&)]:scroll-pt-56">
          {notRead}
        </div>
      )}
      {since.denied ? null : <Fragment key="ticket">{reading}</Fragment>}
    </TicketOnScreen>
  );
}

/** A part of the ticket that depends on its status: left out of a ticket that is an older one. */
export function AsRead({ children }: { children: ReactNode }) {
  return useTicketOnScreen().kept ? null : children;
}

/**
 * What became of a reply's email: what an answer said since the ticket was read, else `read`. Null
 * when a new try may have sent it and nobody knows. `told` is whether it is from such an answer. The
 * thread and the form both ask here, so they never say two things of one email.
 */
export function useEmailOf(
  replyId: string | null,
  read: ReplyEmailStatus | null,
): { email: ReplyEmailStatus | null; told: boolean } {
  const { since } = useTicketOnScreen();
  const answered = replyId === null ? undefined : since.emails?.[replyId];
  return answered === undefined ? { email: read, told: false } : { email: answered, told: true };
}

/**
 * Hands on what an action's answer says of the ticket (`news`, null when it says nothing), once.
 * Not when the ticket was read with that answer: the page reads it after the action, so it knows.
 */
export function useTell(answer: object, news: Since | null): void {
  const { reading, tell } = useTicketOnScreen();
  const seen = useRef<{ answer: object | null; reading: ReactNode }>({ answer: null, reading });
  // Before anything is painted: an older ticket never says for a moment what is not true any more.
  useLayoutEffect(() => {
    const newer = answer !== seen.current.answer && reading === seen.current.reading;
    seen.current = { answer, reading };
    if (newer && news) tell(news);
  });
}
