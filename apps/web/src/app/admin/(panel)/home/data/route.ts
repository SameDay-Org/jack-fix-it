import { unstable_rethrow } from "next/navigation";

import { apiGet } from "@/lib/api";
import { fromThisSite, staffAuth } from "@/lib/session";

/**
 * The home board's data for the open board in the browser (#778): `GET /admin/home/data`, one
 * read of `GET /v1/admin/home` (#777) with the staff member's own sign-in, answered as JSON.
 * The board's reader (`(home)/use-live-home.ts`) is its only caller, one request at a time; the
 * API's token stays on the server.
 *
 * - Only a request from this site is answered (`fromThisSite`): anything else gets 403 before
 *   the session is looked at.
 * - A staff session, or a redirect, as for a page (`staffAuth`): an expired access token goes
 *   through the one-time refresh and comes back here; no session ends at the sign-in page, and
 *   one with a temporary password at the change of it (#857). Neither is JSON, and the reader
 *   then hands over to the page.
 * - The answer is the board as the API typed it, written again here: no header of the API is
 *   passed on, and nothing is cached.
 * - A failure answers a fixed status with no body, whichever call failed: the staff check
 *   (`/v1/auth/me` down, late or answering an error) or the board's own read.
 */

const HEADERS = { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" };

function fail(status: 403 | 502): Response {
  return new Response(null, { status, headers: HEADERS });
}

export async function GET(request: Request): Promise<Response> {
  if (!fromThisSite(request)) return fail(403);
  try {
    const auth = await staffAuth();
    return Response.json(await apiGet("/v1/admin/home", auth), { headers: HEADERS });
  } catch (failure) {
    // The session's redirect (to the refresh, or to the end of the session) must leave.
    unstable_rethrow(failure);
    return fail(502);
  }
}
