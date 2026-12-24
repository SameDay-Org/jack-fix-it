import type { components } from "@jack/shared";

import { AGENTS_PATH } from "./agents/agents";
import { DISPUTES_PATH } from "./disputes/disputes";
import { FOLLOWUPS_PATH } from "./followups/followups";
import { KPIS_PATH } from "./kpis/range";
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
};

export type NavGroup = { id: GroupId; sections: Section[] };

/** The sidebar, top to bottom: the work first, then the people it concerns, then the figures. */
export const NAV_GROUPS: NavGroup[] = [
  {
    id: "work",
    sections: [
      { id: "home", href: "/admin", exact: true, key: "h" },
      { id: "queue", href: QUEUE_PATH, also: ["/admin/requests"], key: "q" },
      { id: "followups", href: FOLLOWUPS_PATH, key: "f" },
    ],
  },
  {
    id: "people",
    sections: [
      { id: "pros", href: PROS_PATH, key: "p" },
      { id: "support", href: SUPPORT_PATH, key: "s" },
      { id: "disputes", href: DISPUTES_PATH, key: "d" },
      { id: "agents", href: AGENTS_PATH, key: "a", adminOnly: true },
    ],
  },
  { id: "insight", sections: [{ id: "kpis", href: KPIS_PATH, key: "k" }] },
];

/** The sidebar of someone in this role: the groups with the sections they may open. */
export function navFor(role: components["schemas"]["UserRole"]): NavGroup[] {
  return NAV_GROUPS.map(({ id, sections }) => ({
    id,
    sections: sections.filter((section) => !section.adminOnly || role === "admin"),
  }));
}
