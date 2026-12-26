import { BUTTON_BOX } from "@/components/panel/button";
import { PageHeader } from "@/components/panel/page-header";
import { SkeletonControl, SkeletonLine, SkeletonWords } from "@/components/panel/skeleton";
import { FACT, HEAD, LIST, ROWS } from "@/components/panel/work-list";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";
import { cn } from "@/lib/utils";

import { FACTS, LINE, MANAGE, NAMED, PERSON, WHO } from "./frame";
import { columnsText } from "./text";

const SHOWN = 5;

/**
 * The team's frame while the API answers, in the page's own layout: its heading, its sentence and
 * the room of its button, then the header and rows of the table from 1024 px, a card per person
 * under that. Who they are and what is offered on each are only known when they arrive.
 */
export default async function AgentsLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  const { person, role, status, password } = columnsText(t);
  // An account that is well: words, no badge (`AgentRow`).
  const facts = [
    [role, t("admin.roles.agent")],
    [status, t("admin.agents.status.active")],
    [password, t("admin.agents.passwords.own")],
  ] as const;
  return (
    <div aria-busy="true" className="flex flex-col gap-6">
      <PageHeader
        title={t("admin.agents.title")}
        description={t("admin.agents.subtitle")}
        actions={
          <SkeletonControl className={cn(BUTTON_BOX, "border-transparent")}>
            {t("admin.agents.create.open")}
          </SkeletonControl>
        }
      />
      <p role="status" className="sr-only">
        {t("admin.agents.loading")}
      </p>
      <div aria-hidden data-part="list" className={LIST}>
        <div data-part="head" className={cn(HEAD, LINE, "max-lg:hidden")}>
          {[person, role, status, password].map((column) => (
            <SkeletonWords key={column}>{column}</SkeletonWords>
          ))}
        </div>
        <ul className={ROWS}>
          {Array.from({ length: SHOWN }, (_, row) => (
            <li key={row} className={PERSON}>
              <div className={LINE}>
                <div className={WHO}>
                  <span className={NAMED}>
                    <SkeletonLine className="w-36" />
                  </span>
                  <SkeletonLine size="xs" className="w-48 max-w-full" />
                  <SkeletonLine size="xs" className="w-28" />
                </div>
                <div data-part="facts" className={FACTS}>
                  {facts.map(([label, value]) => (
                    <div key={label} className={FACT}>
                      <SkeletonWords className="shrink-0 text-xs lg:hidden">{label}</SkeletonWords>
                      <SkeletonWords>{value}</SkeletonWords>
                    </div>
                  ))}
                </div>
                {/* The oldest account is an admin's, who has made the others: no button there. */}
                {row === 0 ? null : (
                  <div data-part="manage" className={MANAGE}>
                    <SkeletonControl className={cn(BUTTON_BOX, "border-transparent")}>
                      {t("admin.agents.manage")}
                    </SkeletonControl>
                  </div>
                )}
              </div>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
