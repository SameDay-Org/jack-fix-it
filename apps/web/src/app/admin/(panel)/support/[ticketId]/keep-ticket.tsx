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

import type { TicketStatus } from "../tickets";

/** What the answers of actions said since the ticket on screen was read. */
type Since = {
  /** The status that the API confirmed last; null once a reply may have moved it since. */
  status?: TicketStatus | null;
  /**
   * The ticket on screen is not to be kept: its thread misses a reply, or what became of its email,
   * or the reader may not read it any more.
   */
  lost?: true;
};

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
 * on the status, and after a reply that was stored, or a new try of its email, nothing is kept. A
 * ticket that is read always wins over all of it.
 *
 * Only while nothing says that the reader may not read it. A ticket that is gone, a read that is
 * refused, and a list of what the reader may do that is without support are all drawn without this,
 * so it goes with all it holds. After an action that was refused (`lost`) it keeps nothing either,
 * since the reads that follow may fail and say nothing. The page gives it a `key` of the staff
 * member and the ticket, so it never shows one person what another was writing.
 */
export function KeepTicket({
  read = false,
  children,
}: {
  /** `children` is the ticket; else it is what to say of one that could not be read. */
  read?: boolean;
  children: ReactNode;
}) {
  const [{ reading, since }, setLast] = useState<{ reading: ReactNode; since: Since }>({
    reading: null,
    since: {},
  });
  if (read && children !== reading) setLast({ reading: children, since: {} });
  const tell = useCallback(
    (news: Since) => setLast((last) => ({ ...last, since: { ...last.since, ...news } })),
    [],
  );
  return (
    <TicketOnScreen value={{ kept: !read, reading, since, tell }}>
      {read ? null : (
        // Under the panel's bar, on a strip of the page's own colour. What takes the focus is scrolled
        // to below both, with room for the three lines it has on the narrowest phone.
        <div className="sticky top-14 z-10 -my-2 bg-panel-canvas py-2 [html:has(&)]:scroll-pt-56">
          {children}
        </div>
      )}
      {read || !since.lost ? <Fragment key="ticket">{reading}</Fragment> : null}
    </TicketOnScreen>
  );
}

/** A part of the ticket that depends on its status: left out of a ticket that is an older one. */
export function AsRead({ children }: { children: ReactNode }) {
  return useTicketOnScreen().kept ? null : children;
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
