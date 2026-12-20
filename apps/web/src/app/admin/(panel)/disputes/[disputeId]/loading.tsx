import { SkeletonCard } from "@/components/panel/skeleton";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";

/** The dispute's frame while the API answers: its summary, the two sides, the decision. */
export default async function DisputeLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div className="flex max-w-5xl flex-col gap-6" aria-busy="true">
      <p role="status" className="text-sm text-panel-muted">
        {t("admin.disputes.detail.loading")}
      </p>
      <div className="flex flex-col gap-4">
        <SkeletonCard lines={1} className="h-24" />
        <div className="grid gap-4 lg:grid-cols-2">
          <SkeletonCard className="h-40" />
          <SkeletonCard className="h-40" />
        </div>
        <SkeletonCard lines={2} className="h-32" />
      </div>
    </div>
  );
}
