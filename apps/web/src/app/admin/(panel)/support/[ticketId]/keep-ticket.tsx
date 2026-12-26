"use client";

import { Fragment, type ReactNode, useState } from "react";

/**
 * The ticket as it was last read, kept while it cannot be read again (#953): a reply being written
 * and what the status control says are in it, and would go with it. What says that it could not be
 * read stands above it then, so nobody takes it for the ticket of now.
 *
 * An action cannot avoid this by not asking for the page: Next draws it again with the answer of
 * any action that renews the session, since that sets cookies. That is the first press after some
 * fifteen minutes on a page, long enough to write a reply.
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
  return (
    <>
      {read ? null : children}
      <Fragment key="ticket">{read ? children : last}</Fragment>
    </>
  );
}
