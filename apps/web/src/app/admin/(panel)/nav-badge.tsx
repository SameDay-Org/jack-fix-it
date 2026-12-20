import { Count } from "@/components/panel/count";

/**
 * A live count beside a section's name: what waits there now. It renders nothing without a
 * count above zero, so a section whose figure does not exist yet (or that the API could not
 * give) simply has no badge. On the icon rail it is a dot on the icon; the sentence for a
 * screen reader is the same.
 */
export function NavBadge({
  count,
  label,
  locale,
}: {
  count: number | null | undefined;
  /** The count in words: "3 due today". */
  label: string;
  locale: string;
}) {
  if (!count || count < 0) return null;
  return (
    <>
      <span
        aria-hidden
        data-count={count}
        className="inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-pill bg-panel-warning px-1.5 text-xs font-bold text-panel-ink rail:absolute rail:top-1.5 rail:right-1.5 rail:size-2 rail:min-w-0 rail:overflow-hidden rail:px-0 rail:text-transparent"
      >
        <Count value={count} locale={locale} />
      </span>
      <span className="sr-only">{label}</span>
    </>
  );
}
