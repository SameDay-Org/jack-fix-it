import { cookies } from "next/headers";
import { notFound } from "next/navigation";

import { EmptyState } from "@/components/panel/empty-state";
import { LiveRows } from "@/components/panel/live-rows";
import { HEAD, LIST, ROWS } from "@/components/panel/work-list";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { apiGet } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";
import { cn } from "@/lib/utils";

import {
  createAgent,
  deactivateAgent,
  reactivateAgent,
  setPermission,
  setTemporaryPassword,
} from "./actions";
import { type AgentActions, AgentRow } from "./agent-row";
import { type Person, personOf } from "./agents";
import { CreateAgent } from "./create-agent";
import { LINE, PERSON } from "./frame";
import { KeptList } from "./kept-list";
import { MARK_COOKIE, markOf } from "./mark";
import { columnsText, createText, rowText } from "./text";

/**
 * The team, oldest account first, with when it was read; or null when the API cannot be read (shown
 * as the error state). With it goes the mark that this request carried (`mark.ts`).
 */
async function loadTeam(
  auth: RequestInit,
  viewer: string,
): Promise<{ people: Person[]; readAt: number; mark: number } | null> {
  // Before the request: what was done by then is in the answer, and what is done later may not be.
  const readAt = Date.now();
  const mark = markOf((await cookies()).get(MARK_COOKIE)?.value);
  try {
    const { staff } = await apiGet("/v1/admin/agents", auth);
    return { people: staff.map((member) => personOf(member, viewer)), readAt, mark };
  } catch {
    return null;
  }
}

const ACTIONS: AgentActions = {
  setPassword: setTemporaryPassword,
  setPermission,
  deactivate: deactivateAgent,
  reactivate: reactivateAgent,
};

/**
 * The people who sign in to the panel (#857), for admins: each account's login, role, status and
 * what its password is, and for an agent, a new temporary password, a switch for each permission
 * (#726), and turning the account off and on. An admin makes an agent's account here with a temporary password and hands it over; nothing
 * is emailed. The API checks again that every call is an admin's, and records every change.
 */
export default async function AgentsPage() {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  if (user.role !== "admin") notFound();
  const t = await getT(toLocale(user.locale));
  const team = await loadTeam(await staffAuth(), user.id);
  const columns = columnsText(t);
  const text = rowText(t);
  const noAgent = team !== null && !team.people.some(({ role }) => role === "agent");

  return (
    <div className="flex flex-col gap-6">
      <CreateAgent
        create={createAgent}
        empty={
          noAgent ? (
            <EmptyState title={t("admin.agents.empty.title")}>
              {t("admin.agents.empty.body")}
            </EmptyState>
          ) : null
        }
        text={createText(t)}
      />
      <KeptList
        text={{ error: t("admin.agents.loadError"), retry: t("admin.agents.retry") }}
        list={
          team === null ? null : (
            <div data-part="list" className={LIST}>
              {/* For the eye: each row says its facts' names itself (`ListFact`). */}
              <div
                aria-hidden
                data-part="head"
                className={cn(HEAD, LINE, "text-panel-muted max-lg:hidden")}
              >
                <span>{columns.person}</span>
                <span>{columns.role}</span>
                <span>{columns.status}</span>
                <span>{columns.password}</span>
              </div>
              <LiveRows className={ROWS}>
                {team.people.map((person) => (
                  <li key={person.id} className={PERSON}>
                    <AgentRow
                      person={person}
                      readAt={team.readAt}
                      mark={team.mark}
                      actions={ACTIONS}
                      text={text}
                    />
                  </li>
                ))}
              </LiveRows>
            </div>
          )
        }
      />
    </div>
  );
}
