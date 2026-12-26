import type { components } from "@jack/shared";

import { AGENTS_PATH } from "./agents/agents";
import { DISPUTES_PATH } from "./disputes/disputes";
import { FOLLOWUPS_PATH } from "./followups/followups";
import { KPIS_PATH } from "./kpis/range";
import type { Permission } from "./permissions";
import { PROS_PATH } from "./pros/pros";
import { QUEUE_PATH } from "./queue/queue";
import type { SectionPlace } from "./section";
import { SUPPORT_PATH } from "./support/tickets";

export type SectionId =
  "home" | "queue" | "followups" | "pros" | "support" | "disputes" | "agents" | "kpis";
export type GroupId = "work" | "people" | "insight";

export type Section = SectionPlace & {
  id: SectionId;
  /** After `g`, the key that opens it. */
  key: string;
  /** An admin's alone: an agent gets no link and no key, and its page is not found. */
  adminOnly?: true;
  /**
   * An agent needs one of these to open it (#726), as its API route does (#724). Without it, any of
   * the staff may: a new section states its own, and `nav.test.ts` holds each to its route.
   */
  anyOf?: readonly Permission[];
};

export type NavGroup = { id: GroupId; sections: Section[] };

/** The sidebar, top to bottom: the work first, then the people it concerns, then the figures. */
const NAV_GROUPS: NavGroup[] = [
  {
    id: "work",
    sections: [
      { id: "home", href: "/admin", exact: true, key: "h" },
      {
        id: "queue",
        href: QUEUE_PATH,
        also: ["/admin/requests"],
        key: "q",
        anyOf: ["manage_requests"],
      },
      { id: "followups", href: FOLLOWUPS_PATH, key: "f", anyOf: ["manage_requests"] },
    ],
  },
  {
    id: "people",
    sections: [
      { id: "pros", href: PROS_PATH, key: "p", anyOf: ["approve_pros", "review_documents"] },
      { id: "support", href: SUPPORT_PATH, key: "s", anyOf: ["support_chat"] },
      { id: "disputes", href: DISPUTES_PATH, key: "d" },
      { id: "agents", href: AGENTS_PATH, key: "a", adminOnly: true },
    ],
  },
  { id: "insight", sections: [{ id: "kpis", href: KPIS_PATH, key: "k" }] },
];

/**
 * The sidebar of someone in this role with these permissions: the groups with the sections they may
 * open. `null`: the API can't say what they may do, so all their role could open. A link is no way
 * in: the API refuses what they may not read.
 */
export function navFor(
  role: components["schemas"]["UserRole"],
  permissions: readonly Permission[] | null,
): NavGroup[] {
  const mayOpen = ({ adminOnly, anyOf }: Section): boolean =>
    adminOnly
      ? role === "admin"
      : !anyOf || permissions === null || anyOf.some((one) => permissions.includes(one));
  return NAV_GROUPS.map(({ id, sections }) => ({ id, sections: sections.filter(mayOpen) }));
}
