"use client";

import { createContext, Fragment, type ReactNode, useCallback, useContext, useState } from "react";

type OnScreen = {
  /** The ticket on screen is an older one: it could not be read again. */
  kept: boolean;
  /** The ticket on screen, as the page drew it: another one each time that it is read. */
  reading: ReactNode;
  /** How many replies were answered, or may have been stored: each may move the ticket's status. */
  replies: number;
  replied: () => void;
};

const TicketOnScreen = createContext<OnScreen>({
  kept: false,
  reading: null,
  replies: 0,
  replied: () => {},
});

export const useTicketOnScreen = () => useContext(TicketOnScreen);

/**
 * The ticket as it was last read, kept while it cannot be read again (#953): a reply being written
 * and what the status control says are in it, and would go with it. What says that it could not be
 * read stands above it then and stays in view, so nobody takes it for the ticket of now.
 *
 * An action cannot avoid this by not asking for the page: Next draws it again with the answer of
 * any action that renews the session, since that sets cookies. That is the first press after some
 * fifteen minutes on a page, long enough to write a reply.
 *
 * The ticket it keeps may be older than a change that was just saved. So nothing in it says what
 * was true before that: `AsRead` leaves out what depends on the status, and the status control and
 * a reply's email go by the answers that came since (`useNews`).
 *
 * Only for a ticket that could not be read. One that is gone, or that the reader may not read any
 * more, is another page, and this goes with all it holds. The page gives it a `key` of the staff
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
  const [last, setLast] = useState<ReactNode>(null);
  if (read && children !== last) setLast(children);
  const [replies, setReplies] = useState(0);
  const replied = useCallback(() => setReplies((count) => count + 1), []);
  const reading = read ? children : last;
  return (
    <TicketOnScreen value={{ kept: !read, reading, replies, replied }}>
      {read ? null : (
        // Under the panel's bar, on a strip of the page's own colour. What takes the focus is scrolled
        // to below both, with room for the three lines it has on the narrowest phone.
        <div className="sticky top-14 z-10 -my-2 bg-panel-canvas py-2 [html:has(&)]:scroll-pt-56">
          {children}
        </div>
      )}
      <Fragment key="ticket">{reading}</Fragment>
    </TicketOnScreen>
  );
}

/** A part of the ticket that depends on its status: left out of a ticket that is an older one. */
export function AsRead({ children }: { children: ReactNode }) {
  return useTicketOnScreen().kept ? null : children;
}

/**
 * Whether an action's answer is newer than the ticket on screen. One that is drawn with the answer
 * is not older than it: the page reads the ticket after the action.
 */
export function useNews(answer: object): boolean {
  const { reading } = useTicketOnScreen();
  const [seen, setSeen] = useState({ answer, reading, news: false });
  if (reading !== seen.reading) setSeen({ answer, reading, news: false });
  else if (answer !== seen.answer) setSeen({ answer, reading, news: true });
  return seen.news;
}
