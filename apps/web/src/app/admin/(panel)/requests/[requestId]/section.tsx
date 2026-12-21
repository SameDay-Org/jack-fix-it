import { BackLink as KitBackLink } from "@/components/panel/detail";

import { QUEUE_PATH } from "../../queue/queue";

// The request card's frame is the kit's frame of a record's page (`components/panel/detail.tsx`),
// shared with the pro and dispute pages (#781); the card's files keep reading it from here.
export {
  ACTIONS,
  ASIDE,
  BADGES,
  COLUMNS,
  FACTS,
  HEADER,
  HEADER_TEXT,
  KEY_FACT,
  KEY_FACTS,
  KeyFact,
  KEY_TERM,
  KEY_VALUE,
  Nothing,
  PAGE,
  PANEL,
  PARTS,
  ROW,
  Section,
  SECTION,
  SECTION_HEAD,
  SECTION_TITLE,
  SUBHEAD,
  SURFACE,
  TERM,
} from "@/components/panel/detail";

/** Back to the queue. */
export function BackLink({ label }: { label: string }) {
  return <KitBackLink href={QUEUE_PATH} label={label} />;
}
