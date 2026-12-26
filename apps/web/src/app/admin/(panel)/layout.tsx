import {
  BadgeCheck,
  CalendarClock,
  ChartLine,
  House,
  LifeBuoy,
  ListTodo,
  LogOut,
  Scale,
  Users,
  type LucideIcon,
} from "lucide-react";
import { cookies } from "next/headers";
import { Suspense, type ReactNode } from "react";

import { PAGE_WIDTH } from "@/components/panel/detail";
import { Toaster } from "@/components/panel/toast";
import { Badge } from "@/components/ui/badge";
import { ErrorCopyProvider } from "@/features/site/error-copy";
import { panelErrorCopy } from "@/features/site/error-copy-server";
import { siteFont } from "@/features/site/font";
import { Wordmark } from "@/features/site/wordmark";
import { locales } from "@/i18n/config";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { apiGet } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";

import { logout } from "../logout/actions";
import { Breadcrumbs } from "./breadcrumbs";
import { LastUpdated } from "./last-updated";
import { navFor, type SectionId } from "./nav";
import { NavBadge } from "./nav-badge";
import { LiveNavBadge } from "./nav-counts";
import { NavLink } from "./nav-link";
import { KEYS_COOKIE, KEYS_OFF } from "./keys";
import { ReaderZone } from "./local-time";
import { myPermissions } from "./my-permissions";
import { NavProgress } from "./nav-progress";
import type { Permission } from "./permissions";
import { RAIL_COOKIE, RAIL_ON } from "./rail";
import { ShellBody, ShellFrame } from "./shell-frame";
import { HelpButton, Shortcuts, ShortcutSwitch } from "./shortcuts";
import { DrawerButton, DrawerClose, RailToggle, Sidebar } from "./sidebar";
import { toZone, ZONE_COOKIE } from "./time-zone";
import { LanguageSwitch, UserMenu } from "./user-menu";

const ICONS: Record<SectionId, LucideIcon> = {
  home: House,
  queue: ListTodo,
  followups: CalendarClock,
  pros: BadgeCheck,
  support: LifeBuoy,
  disputes: Scale,
  agents: Users,
  kpis: ChartLine,
};

/**
 * The reader's open follow-ups due by tonight, for the nav badge; none when the API cannot say, nor
 * for an agent who may not read them (#726): asking would be refused, and logged, on every page.
 */
async function dueToday(permissions: readonly Permission[] | null): Promise<number | null> {
  if (permissions?.includes("manage_requests") === false) return null;
  try {
    return (await apiGet("/v1/admin/followups/summary", await staffAuth())).due_today;
  } catch {
    return null;
  }
}

/**
 * The panel shell: every page under it requires a staff session (requireStaff, checked against
 * the API on each request). A navy sidebar (a drawer on a small screen), a slim top bar, and
 * the page. It is a server component; what needs the browser is in small client components
 * (the frame's state, the sidebar's drawer, the shortcuts, the progress bar, the account menu).
 * The design language is docs/design/panel.md.
 */
export default async function PanelLayout({ children }: { children: ReactNode }) {
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  const role = user.role === "admin" ? t("admin.roles.admin") : t("admin.roles.agent");
  const name = [user.first_name, user.last_name].filter(Boolean).join(" ").trim() || user.email;
  const jar = await cookies();
  const rail = jar.get(RAIL_COOKIE)?.value === RAIL_ON;
  // The single-key shortcuts are on unless the reader turned them off (WCAG 2.1.4).
  const keys = jar.get(KEYS_COOKIE)?.value !== KEYS_OFF;
  const zone = toZone(jar.get(ZONE_COOKIE)?.value);
  const permissions = await myPermissions();
  const due = await dueToday(permissions);
  // A section's live count. Follow-ups has its own on every page: the reader's, due now. The
  // others' come from the home board while it is open (`LiveNavBadge`), and from nothing else.
  const badges: Partial<Record<SectionId, ReactNode>> = {
    followups: (
      <NavBadge
        count={due}
        label={t("admin.nav.followupsDue", { count: due ?? 0 })}
        locale={locale}
      />
    ),
  };
  const groups = navFor(user.role, permissions);
  const sections = groups
    .flatMap((group) => group.sections)
    .map((section) => ({
      ...section,
      label: t(`admin.nav.${section.id}`),
    }));
  const keysSwitch = {
    label: t("admin.shell.shortcuts.switch.label"),
    on: t("admin.shell.shortcuts.switch.on"),
    off: t("admin.shell.shortcuts.switch.off"),
    onHint: t("admin.shell.shortcuts.switch.onHint"),
    offHint: t("admin.shell.shortcuts.switch.offHint"),
  };

  return (
    <ShellFrame
      initialRail={rail}
      initialKeys={keys}
      lang={locale}
      className={`${siteFont.className} min-h-dvh bg-panel-canvas text-panel-ink lg:flex [html:has(&)]:scroll-pt-14`}
    >
      <a
        href="#panel-main"
        className="sr-only rounded-pill bg-panel-raised px-4 py-3 text-sm font-semibold text-panel-ink shadow-panel-overlay outline-none focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus-visible:ring-2 focus-visible:ring-panel-brand-ink"
      >
        {t("admin.shell.skip")}
      </a>
      <Suspense>
        <NavProgress />
      </Suspense>
      <Sidebar label={t("admin.nav.label")}>
        <div className="flex h-14 shrink-0 items-center justify-between gap-2 border-b border-panel-nav-line pr-2 pl-6 rail:justify-center rail:px-0">
          <p className="flex min-w-0 flex-col leading-tight rail:hidden">
            <span className="truncate font-extrabold tracking-tight">
              <Wordmark name={t("brand.name")} />
            </span>
            <span className="truncate text-xs text-panel-nav-muted">{t("admin.title")}</span>
          </p>
          <RailToggle
            collapse={t("admin.shell.rail.collapse")}
            expand={t("admin.shell.rail.expand")}
          />
          <DrawerClose label={t("admin.shell.menu.close")} />
        </div>
        <nav aria-label={t("admin.nav.label")} className="flex flex-1 flex-col gap-4 px-3 py-4">
          {groups.map((group) => (
            <div key={group.id} className="flex flex-col gap-1">
              <p
                id={`panel-nav-${group.id}`}
                className="px-3 text-xs font-semibold tracking-wide text-panel-nav-muted uppercase rail:sr-only"
              >
                {t(`admin.shell.groups.${group.id}`)}
              </p>
              <ul aria-labelledby={`panel-nav-${group.id}`} className="flex flex-col gap-1">
                {group.sections.map(({ id, key, href, exact, also }) => {
                  const Icon = ICONS[id];
                  return (
                    <li key={id}>
                      <NavLink
                        place={{ href, exact, also }}
                        icon={<Icon aria-hidden className="size-5 shrink-0" />}
                        label={t(`admin.nav.${id}`)}
                        shortcut={key}
                        badge={badges[id] ?? <LiveNavBadge section={id} locale={locale} />}
                      />
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>
      </Sidebar>
      <ShellBody className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center gap-3 border-b border-panel-line bg-panel-raised px-4 md:px-8">
          <DrawerButton label={t("admin.shell.menu.open")} />
          <Breadcrumbs
            label={t("admin.shell.breadcrumbs")}
            sections={sections.map(({ href, exact, also, label }) => ({
              href,
              exact,
              also,
              label,
            }))}
          />
          <LastUpdated
            locale={locale}
            text={t("admin.shell.updated", { when: "{when}" })}
            words={{
              live: t("admin.shell.live"),
              reconnecting: t("admin.shell.reconnecting"),
            }}
          />
          <HelpButton label={t("admin.shell.shortcuts.open")} />
          <UserMenu label={t("admin.shell.account")} name={name}>
            <div className="flex flex-col gap-1 px-4 py-3">
              <p className="text-sm font-semibold break-words">{name}</p>
              {name === user.email ? null : (
                <p className="text-xs break-all text-panel-muted">{user.email}</p>
              )}
              <Badge variant="muted" className="mt-1 self-start bg-panel-sunken">
                {role}
              </Badge>
            </div>
            <div className="border-t border-panel-line">
              <LanguageSwitch
                locale={locale}
                label={t("site.language.label")}
                languages={locales.map((value) => ({ value, name: t(`site.language.${value}`) }))}
                error={t("admin.shell.languageError")}
              />
            </div>
            <ShortcutSwitch text={keysSwitch} className="border-t border-panel-line px-4 py-2" />
            <form action={logout} className="border-t border-panel-line p-2">
              <button
                type="submit"
                className="flex h-12 w-full items-center gap-3 rounded-sm px-2 text-sm font-semibold text-panel-ink outline-none hover:bg-panel-sunken focus-visible:ring-2 focus-visible:ring-panel-brand-ink lg:h-10"
              >
                <LogOut aria-hidden className="size-4 shrink-0" />
                {t("admin.logout")}
              </button>
            </form>
          </UserMenu>
        </header>
        <main id="panel-main" tabIndex={-1} className="flex-1 py-6 outline-none md:py-8">
          {/* Every page in one centred width (`PAGE_WIDTH`), bigger on a wide screen. */}
          <div data-panel-page className={PAGE_WIDTH}>
            {/* A page that fails keeps the frame and speaks the staff member's language (#462). */}
            <ErrorCopyProvider copy={panelErrorCopy(t)}>
              <ReaderZone zone={zone}>{children}</ReaderZone>
            </ErrorCopyProvider>
          </div>
        </main>
      </ShellBody>
      {/* Beside the sidebar and the page, in neither: the list opens over both. */}
      <Shortcuts
        routes={sections.map(({ key, href, label }) => ({
          key,
          href,
          label: t("admin.shell.shortcuts.goTo", { section: label }),
        }))}
        text={{
          title: t("admin.shell.shortcuts.title"),
          close: t("admin.shell.shortcuts.close"),
          help: t("admin.shell.shortcuts.help"),
          then: t("admin.shell.shortcuts.then"),
          toggle: keysSwitch,
        }}
      />
      <Toaster dismissLabel={t("admin.shell.dismiss")} />
    </ShellFrame>
  );
}
