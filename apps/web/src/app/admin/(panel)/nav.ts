import { DISPUTES_PATH } from "./disputes/disputes";
import { FOLLOWUPS_PATH } from "./followups/followups";
import { KPIS_PATH } from "./kpis/range";
import { PROS_PATH } from "./pros/pros";
import { QUEUE_PATH } from "./queue/queue";
import type { SectionPlace } from "./section";
import { SUPPORT_PATH } from "./support/tickets";

export type SectionId = "home" | "queue" | "followups" | "pros" | "support" | "disputes" | "kpis";
export type GroupId = "work" | "people" | "insight";

export type Section = SectionPlace & {
  id: SectionId;
  /** After `g`, the key that opens it. */
  key: string;
};

/** The sidebar, top to bottom: the work first, then the people it concerns, then the figures. */
export const NAV_GROUPS: { id: GroupId; sections: Section[] }[] = [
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
    ],
  },
  { id: "insight", sections: [{ id: "kpis", href: KPIS_PATH, key: "k" }] },
];
