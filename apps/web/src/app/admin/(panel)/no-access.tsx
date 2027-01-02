import { Lock } from "lucide-react";
import type { TFunction } from "i18next";
import Link from "next/link";

import { buttonClass } from "@/components/panel/button";
import { EmptyState } from "@/components/panel/empty-state";
import { PageHeader } from "@/components/panel/page-header";
import { PANEL_PATH } from "@/lib/session";

import { DropKeptPages } from "../kept-pages";

/**
 * A page that the reader's permissions do not open (#726): the API refused what it reads
 * (`lacksPermission`). It is no error and there is nothing to try again; an admin can open it.
 * Announced, since a page that reads itself again can turn into it. The pages that were read before
 * it are not shown again (#1017).
 */
export function NoAccess({ title, t }: { title: string; t: TFunction }) {
  return (
    <div className="flex flex-col gap-6">
      <DropKeptPages />
      <PageHeader title={title} />
      <div role="alert">
        <EmptyState
          icon={Lock}
          title={t("admin.noAccess.title")}
          action={
            <Link href={PANEL_PATH} className={buttonClass()}>
              {t("admin.error.home")}
            </Link>
          }
        >
          {t("admin.noAccess.body")}
        </EmptyState>
      </div>
    </div>
  );
}
