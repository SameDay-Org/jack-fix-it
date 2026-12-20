import { PageHeader } from "@/components/panel/page-header";
import { Skeleton, SkeletonRow } from "@/components/panel/skeleton";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";

/** The follow-ups' frame while the API answers: the page's own heading, the views, gray rows. */
export default async function FollowupsLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div className="flex max-w-6xl flex-col gap-6" aria-busy="true">
      <PageHeader
        title={t("admin.followups.title")}
        description={<span role="status">{t("admin.followups.loading")}</span>}
      />
      <div aria-hidden className="flex flex-wrap gap-2">
        <Skeleton className="h-9 w-20 rounded-pill" />
        <Skeleton className="h-9 w-24 rounded-pill" />
        <Skeleton className="h-9 w-28 rounded-pill" />
      </div>
      <ul
        aria-hidden
        className="overflow-hidden rounded-md border border-panel-line bg-panel-raised"
      >
        {Array.from({ length: 5 }, (_, index) => (
          <SkeletonRow key={index} />
        ))}
      </ul>
    </div>
  );
}
