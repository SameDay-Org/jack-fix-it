import type { Metadata } from "next";

import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { apiGet } from "@/lib/api";
import {
  BUSY_PATH,
  CHANGE_PATH,
  LOGIN_PATH,
  PANEL_PATH,
  requireStaff,
  staffAuth,
} from "@/lib/session";

import { HomeBoard } from "./board";
import { homeRefreshMs } from "./config";
import type { HomeAnswer } from "./home";
import { boardWords } from "./messages";

type T = Awaited<ReturnType<typeof getT>>;

/** The board, or null when the API cannot be read (shown as the error state). */
async function loadHome(): Promise<HomeAnswer | null> {
  // Outside the try: a sign-in that ended redirects to the sign-in page, never to the error.
  const auth = await staffAuth();
  try {
    return await apiGet("/v1/admin/home", auth);
  } catch {
    return null;
  }
}

/** The page's own title, "John Got It Operations": the server's, and what the count is added to. */
function documentTitle(t: T): string {
  return t("admin.home.documentTitle", { brand: t("brand.name") });
}

/**
 * The tab's title, "John Got It Operations". It reads no board: the panel prefetches the
 * sidebar's Home link from every page, and that prefetch makes the title, so a count here would
 * read the board on every page view (the 10 s read must be its only caller, #790 Vault N4).
 * What waits comes into the tab in the browser, from the board's own reads (`TitleCount`).
 */
export async function generateMetadata(): Promise<Metadata> {
  const user = await requireStaff();
  return { title: documentTitle(await getT(toLocale(user.locale))) };
}

/**
 * The panel's home (#778): every member of staff lands here. The page reads the board once
 * (#777) and hands it to the open board (`HomeBoard`), with the sentences it speaks and how
 * often it reads again; from there the board keeps itself current in the browser, through
 * `GET /admin/home/data`, and this page is not read again for it.
 */
export default async function PanelHome() {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  return (
    <HomeBoard
      initial={await loadHome()}
      words={boardWords(locale)}
      locale={locale}
      title={documentTitle(t)}
      // Staff accounts are created with a first name; the email only stands in when it is missing.
      name={user.first_name?.trim() || user.email}
      homePath={PANEL_PATH}
      reading={{
        everyMs: homeRefreshMs("ok"),
        slowMs: homeRefreshMs("failed"),
        signInPath: LOGIN_PATH,
        changePath: CHANGE_PATH,
        busyPath: BUSY_PATH,
      }}
    />
  );
}
