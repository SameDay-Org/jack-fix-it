import { PageHeader } from "@/components/panel/page-header";
import { SkeletonCard, SkeletonStat } from "@/components/panel/skeleton";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";

/**
 * While the figures load on the way in: the page's frame (its heading, the range control, ten
 * figures, the charts), so nothing jumps when they arrive. A change of range keeps the
 * previous figures on screen instead (the control says it is updating).
 */
export default async function KpisLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div aria-busy="true" className="flex max-w-5xl flex-col gap-6">
      <PageHeader
        title={t("admin.kpis.title")}
        description={<span role="status">{t("admin.kpis.loading")}</span>}
      />
      <SkeletonCard lines={2} className="h-36" />
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {Array.from({ length: 10 }, (_, index) => (
          <SkeletonStat key={index} delta className="h-44" />
        ))}
      </div>
      <SkeletonCard lines={4} className="h-72" />
    </div>
  );
}
