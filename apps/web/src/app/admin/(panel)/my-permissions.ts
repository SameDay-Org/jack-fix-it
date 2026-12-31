import { cache } from "react";

import { ApiError, apiGet } from "@/lib/api";
import { staffAuth } from "@/lib/session";

import type { Permission } from "./permissions";

/**
 * What the reader may do in the panel (#726), as the API has it now; null when it can't be read,
 * and nothing when the API refuses to say: they are no staff member then, or not any more.
 * For what is shown and no more: the API checks every call by itself (#724). Cached per request,
 * so the layout and the page share one call.
 */
export const myPermissions = cache(async (): Promise<readonly Permission[] | null> => {
  const auth = await staffAuth(); // outside the try: a session that is over leaves by its redirect
  try {
    return (await apiGet("/v1/admin/me", auth)).permissions;
  } catch (failure) {
    const refused = failure instanceof ApiError && [401, 403].includes(failure.status);
    return refused ? [] : null;
  }
});
