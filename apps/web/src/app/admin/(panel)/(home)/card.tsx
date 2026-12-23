import { TriangleAlert } from "lucide-react";
import Link from "next/link";

import { Badge } from "@/components/panel/badge";
import { Count } from "@/components/panel/count";
import { ListRow } from "@/components/panel/list-row";
import type { Locale } from "@/i18n/config";

import { cardLine, itemMeta, itemTitle } from "./copy";
import {
  CARD,
  CARD_COUNT,
  CARD_HEAD,
  CARD_LINE,
  CARD_LINE_OVERDUE,
  CARD_TITLE_ROW,
  SEE_ALL,
} from "./frame";
import { CARD_HREF, markerOf, oldestOverdue, type ShownCard } from "./home";
import { CardRows } from "./rows";
import type { T } from "./words";

/** A row opens a panel page; anything else the API might send is shown, not followed. */
function panelPath(path: string): string | undefined {
  return path.startsWith("/admin/") ? path : undefined;
}

/**
 * One work area on the board (#778): a region named by its heading, how many rows wait and
 * since when, up to five of them, each a link to its page, and the way to its list (if it has one). A
 * card with nothing waiting says so in one quiet line, in its head. A row's name is shown
 * whole, on as many lines as it takes (a first name is never cut, #790 Vault N3).
 * On the open board a row that arrives opens tinted and one that left closes (rows.tsx). A card
 * whose oldest row is past its target says so in its head, whichever rows it shows.
 */
export function HomeCardView({
  card,
  nowMs,
  t,
  locale,
}: {
  card: ShownCard;
  nowMs: number;
  t: T;
  locale: Locale;
}) {
  const id = `home-card-${card.key}`;
  const title = t(`admin.home.card.${card.key}.title`);
  const href = CARD_HREF[card.key];
  // An empty card says so where a busy one says how long its oldest row has waited.
  const line = card.count === 0 ? t(`admin.home.card.${card.key}.empty`) : cardLine(card, nowMs, t);

  return (
    <section aria-labelledby={id} data-card={card.key} className={CARD}>
      <div className={CARD_HEAD}>
        <div className={CARD_TITLE_ROW}>
          <h2 id={id} className="min-w-0 text-sm font-semibold break-words text-panel-ink">
            {title}
          </h2>
          {href ? (
            <Link href={href} className={SEE_ALL}>
              {t("admin.home.seeAll")}
              <span className="sr-only">: {title}</span>
            </Link>
          ) : null}
        </div>
        <p className={CARD_COUNT}>
          <Count
            value={card.count}
            locale={locale}
            className="text-3xl font-bold text-panel-ink tabular-nums"
          />
          <span className="text-sm text-panel-muted">
            {t(`admin.home.card.${card.key}.unit`, { count: card.count })}
          </span>
        </p>
        {line && oldestOverdue(card, nowMs) ? (
          // Past its target: said in the head, where a row further down than the five cannot.
          <p className={CARD_LINE_OVERDUE}>
            <TriangleAlert aria-hidden className="size-3.5 shrink-0 text-panel-danger" />
            <span className="min-w-0">
              {line} · {t("admin.home.card.pastTarget")}
            </span>
          </p>
        ) : line ? (
          <p className={CARD_LINE}>{line}</p>
        ) : null}
      </div>
      <CardRows
        rows={(card.count > 0 ? card.items : []).map((item) => {
          const marker = markerOf(item, card, nowMs);
          return {
            id: item.id,
            node: (
              <ListRow
                href={panelPath(item.href_path)}
                density="compact"
                wrap
                title={itemTitle(card.key, item, t, locale)}
                meta={itemMeta(card.key, item, nowMs, t)}
                trailing={
                  marker === "urgent" ? (
                    <Badge tone="urgent">
                      <TriangleAlert aria-hidden className="size-3.5 text-panel-danger" />
                      {t("admin.home.marker.urgent")}
                    </Badge>
                  ) : marker === "new" ? (
                    <Badge tone="info">{t("admin.home.marker.new")}</Badge>
                  ) : null
                }
              />
            ),
          };
        })}
      />
    </section>
  );
}
