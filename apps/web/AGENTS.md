# apps/web

Next.js 16 (App Router, React 19.3, TypeScript), Tailwind v4, i18next. Root `AGENTS.md` rules
apply.

- Routes: the landing and SEO pages go in `src/app/(marketing)/`, the admin/BDC panel in
  `src/app/admin/` (its layout sets `noindex`). Server components are the default.
- Strings: `src/i18n/locales/{en,es}.json`. Server components translate with
  `getT(locale)` from `src/i18n/server.ts`, which builds a fresh i18next instance per call.
  A count's words take i18next's plural keys: `_one`, `_other` and `_many` in both catalogs
  (Spanish says `many` for a million; English never reads it, but the two keep the same keys),
  and `_zero` when nothing has its own sentence.
- API calls: `src/lib/api.ts`, typed from `@jack/shared`. Server-side requests use
  `API_INTERNAL_URL` (the api service's private domain on Railway). API types are generated,
  never written by hand.
- Styling: Tailwind classes using the brand tokens in `src/app/globals.css` `@theme`, the deck
  palette described in `docs/design/README.md` and provisional until the design system (D2.1,
  #18). Colors: `navy-900`, `navy-700`, `green-500`, `green-700`, `white`, `gray-50`,
  `gray-500`, `danger`, `success`, `warning`, `receipt-seen` (the chat "seen" tick, on navy
  only: 1.8:1 on white); radius: `sm`, `md`, `lg`, `xl`, `pill`. They mirror
  `apps/mobile/src/theme/tokens.json` (the source) and `src/theme/tokens.test.ts` fails when the
  two drift. Muted text is `gray-500`, never navy with opacity; `green-500` is decoration only on
  light surfaces, never text.
- The panel (`src/app/admin/`, D16.1, #80) is staff only. `src/lib/session.ts` keeps the API's
  tokens in httpOnly cookies (`jfi_at`, `jfi_rt`: SameSite=Strict, Path=/admin, Secure when
  deployed); client components never receive a token. Pages under `src/app/admin/(panel)/` call
  `requireStaff()`, which checks `GET /v1/auth/me` on every request. Only server actions and
  route handlers may write cookies, so an expired access token goes through
  `/admin/session/refresh` (one refresh, both cookies rotated) and any failure through
  `/admin/session/end`. Each login gets a session id: `jfi_sid` is `<sid>.<user id>` and only
  login sets it (and the change of a temporary password, which the API answers with a new
  session); the token cookies are `<sid>.<token>` and count only under the current sid, with
  `/me` answering that user (a late refresh cannot revive a logout or switch user). `jfi_reader`
  (`src/lib/reader.ts`, #1017) is the one cookie of a session that a script can read: a random
  value per sign-in, at the whole site's path, set and removed with the session. It opens nothing,
  and no check of a session and no API call may use it. Both session routes act only on
  same-origin requests (`fromThisSite`). Every API call has the `API_TIMEOUT_MS` deadline, body
  included, and sign-out clears the cookies before it revokes. Server actions keep Next's
  Origin check: never set `serverActions.allowedOrigins`. `/admin` responses are
  `Cache-Control: no-store` (`next.config.ts`).
- The browser's router keeps the panel's pages and draws them again on Back with no request. One
  rule says when it may (`KeptPages`, `src/app/admin/kept-pages.tsx`, in the layout above every
  panel route, #1017): while `jfi_reader` is the one the panel was drawn for, and until a page said
  that something is not the reader's to see; else, and when the cookie is missing, the address is
  loaded from the server. A page never has a rule of its own: one that says so without `NoAccess` or
  `MissingRecord` draws a `<DropKeptPages />`.
- Panel pages that call staff routes take the bearer from `staffAuth()` (`src/lib/session.ts`:
  `requireStaff()` first, then the login's access token) and spread it into `apiGet` /
  `apiPatch`, with `params` for the path's `{placeholders}` and `query` for its query string
  (`src/lib/api.ts`). A server action is a public endpoint: it validates its input and takes
  the bearer from `staffActionAuth()`, never `staffAuth()` or `requireStaff()`. An action must
  not redirect to `/admin/session/refresh` or `/admin/session/end`: Next follows an action's
  redirect on the server and drops its Set-Cookie, so the refresh token would rotate while the
  browser kept the old cookies. `staffActionAuth()` renews or ends the session in place.
- An account whose password is the temporary one an admin typed (`/me` says
  `password_change_required`, #856) opens only `/admin/change-password` (#857). The sign-in goes
  straight there, and `requireStaff()`, `staffAuth()` and `staffActionAuth()` send it there, so a
  panel page, route handler or action that takes its session from them needs no check of its own.
  `(panel)/temporary-password.test.ts` opens every page and route handler to prove it; no test
  opens the actions, whose `staffActionAuth()` is held by `src/lib/session.test.ts`. The change
  page and its action use `requirePasswordChange()` and `passwordChangeAuth()`, which send every
  other account to the panel. What is typed there stays in the inputs: no action state, prop,
  address or log carries a password. Its presses leave one at a time in the whole browser
  (`navigator.locks`, #887): the tabs share one session, which a change ends and replaces.
- **A form with a password that can be shown says `autoComplete="off"` on the `<form>`.** Shown,
  the password is a text field, and a browser writes those in clear to a file of its profile, to
  restore the tab with (measured in Edge, #883). Each field keeps its own value
  (`current-password`, `new-password`), which is what a password manager goes by.
- The agents page (`src/app/admin/(panel)/agents/`, #857) is an admin's: `adminOnly` in `nav.ts`
  gives an agent no link and no shortcut, and the segment's `layout.tsx` gives them a real 404.
  A temporary password is in its input, then in the handover until Done, and nowhere else. The
  component that Done removes is the one that holds it; `use-send.ts` takes it out of the form
  that Next keeps after an action; the actions that send one never revalidate once it is set:
  their answer would redraw the page over the only place where the password still is (one that
  also renews the session does, since Next sends the page with every new cookie). The page says
  that the login has to be a real mailbox: once the agent has their own password, "forgot
  password" sends its code there. An agent's row has a switch for each permission (#726,
  `permission-switches.tsx`); an admin's has none, since their role gives them every one. A
  permission's sentence says when it has no effect yet: the change that gives it one rewrites it.
  A change of one that got no answer stays told (`doubts.ts`), also after the row or the page was
  left, until a list knows: never by when it is drawn, since one that was asked for before the
  change can come after it. The `jfi_agents_mark` cookie says which it is (`mark.ts`). It says the
  same of the list a follow-up is assigned from: whoever the API refused is not offered again until
  a list that was asked for since has them (`requests/refused.ts`).
- The panel's home board (`src/app/admin/(panel)/(home)/`, #778) is drawn on the server, then
  kept current in the browser by one reader (`use-live-home.ts`, on `queue/poller.ts`: one
  request at a time, never a second timer; slow while the tab is hidden, after a read that
  failed and while offline) through `GET /admin/home/data` (`home/data/route.ts`). A route
  handler that answers staff data to the browser follows that one: `fromThisSite` first (403
  before the session is looked at), then `staffAuth()`, `Cache-Control: no-store`, the typed
  answer written again (no header of the API passed on), a fixed status with no body on any
  failure, and `unstable_rethrow` so the session's redirects still leave. No token in any
  answer. It has no rate limit of its own: that reader is its only caller, and another caller
  needs the Vault.
  Support tickets (#274) live in `src/app/admin/(panel)/support/`. An answer that came by
  email (#878) is a stranger's: its entry names no author, its address is said to be the
  email's claim and "Not verified". Each text of a stranger's in the ticket's card, its
  thread and the hint under the reply (name, address, message, email) has a box of its own
  that cuts what is drawn outside it, with no word of the panel's in it: stacked accents would
  cover that label. For a name or an address it is `Boxed` (`conversation.tsx`), with room for
  the letters of other scripts; an inline box cuts nothing, so inside a sentence it is
  `ADDRESS_IN_LINE` (the hint, `page.tsx`, #924). Nothing promises the whole email
  past `MAILBOX_DAYS`, nor that every quote was taken off. Pro approval (#41) is in
  `src/app/admin/(panel)/pros/`. A pro's documents (IDs) and photo open in a new tab through
  the panel's `pros/[proId]/files/[fileId]` route: it reads the pro through the audited API
  detail and passes the file on, never cached, so the storage's signed address never reaches
  the browser (its history, the page's HTML) and never goes into a log or an error.
- The panel's look is `docs/design/panel.md` (#779): read it before touching a panel page.
  - Colors are roles, never a deck token or a literal: `bg-panel-raised`, `text-panel-muted`,
    `border-panel-line` (`src/theme/panel.css`: aliases and mixes of the deck tokens, no new
    hue). `src/theme/panel.test.ts` fails on a literal color, on a role or a contrast ratio the
    document does not state, and on a pair under its bar; a new role goes into the CSS and the
    document's tables together.
  - Pages are built from the kit in `src/components/panel/`: `PageHeader` (the page's one `h1`),
    `Stat`, `ListRow`, `EmptyState`, `ErrorState`, `Badge`, `Button` (`buttonClass()` for a
    link), the fields (`Input`, `Select`, `Textarea`, `Label`), `Skeleton*`, `Toast` (`toast()`
    from `toast-store`), `Kbd`, `Count`, `LiveRows`. A list of records follows the queue ("A
    work list" in the document) on the kit's `work-list.tsx` (`ListTabs`, `ListFact`, the classes
    a page and its loading view share) and `WorkBar`: tabs, a toolbar that stays while it leaves
    the list most of the screen, rows that become cards. A record's page follows the request card
    ("A record's page") on the kit's `detail.tsx` (`Section`, `KeyFact`, `BackLink`, `Nothing`, the
    boxes a page and its loading view share). Every `loading.tsx` is its page's own frame (the same column, the
    page's heading, sentence and controls' room, rows in the page's shape at each width), with
    one `sr-only` `role="status"` sentence; the page's test compares the two
    (`loading-test-helpers.ts`).
  - Motion is CSS from `panel.css` (`animate-panel-*`), and one rule there turns all of it off
    under Reduce Motion: no `motion-safe:` variant and no per-component check. The one
    exception keeps a node for its run to play on (the home board's rows, `(home)/rows.tsx`,
    hold a row that left until it has closed): it asks `prefersReducedMotion()` so nothing is
    held when nothing plays.
  - The shell (`src/app/admin/(panel)/layout.tsx`) is a server component with small client
    parts. Its state is data attributes on the frame, read with the `rail:`, `drawer:` and
    `chord:` variants. A constant or a function exported from a `"use client"` file reaches a
    server component as a reference, not a value: shared constants live in plain files
    (`rail.ts`, `keys.ts`, `nav.ts`, `section.ts`), and `layout.test.ts` checks the layout's
    imports. A preference is a cookie the layout reads (`jfi_rail`, `jfi_keys`). Overlays
    stack: one that closes on Escape or on a click outside stands down under a `dialog[open]`.
  - A moment is a `<LocalTime>`: the reader's own time. The browser leaves its zone in the
    `jfi_zone` cookie on each load (`ReaderZone`), and from the next one on the server's HTML has
    that time too, so no row changes its height as the browser takes over. A cookie can hold any
    text: `toZone` checks it (UTC for what is no zone), and all it ever does is format times.
  - The menu follows the reader's permissions (`myPermissions()`, `GET /v1/admin/me`, #726): a
    section names in `anyOf` (`nav.ts`) what its API route asks for, and `nav.test.ts` compares the
    two. It hides links and keys only: the API is what refuses.
    Its 403 `permission_required` (`lacksPermission()`, `src/lib/api.ts`) is `<NoAccess>` on a page
    and a 403 from a file's route, never the error state; `no-access.test.ts` lists every page by who
    may open it.
  - A record's page names itself in the top bar with `<PanelCrumb>`; a page that reads its data
    again by itself renders `<PanelUpdated>` (`src/components/panel/shell-slots.tsx`). A new
    section is one entry in `nav.ts` (its group, its `g` key), its icon in the layout and one
    `admin.nav.*` string.
- UI kit: shadcn/ui components in `src/components/ui/`, written on the deck tokens (no extra
  color variables: `src/theme/tokens.test.ts` allows only the mobile tokens) with `cn()` from
  `src/lib/utils.ts`. Icons from `lucide-react`. TanStack Table comes with #81.
- User-authored text shown to anyone (review comments first: the public pro profile, #78, and
  any panel view of reviews) renders as escaped plain text only: a React text node, never
  `dangerouslySetInnerHTML`, no markdown and no auto-linked URLs, emails or phones. The API's
  contact redaction is not HTML sanitization: `<svg onload=alert(390)>` is stored and returned
  verbatim as a JSON string, so only the rendering keeps it inert (#392).
- The product showcase (#403) is `src/app/(showcase)/`: `/app` in English and `/es/app` in
  Spanish, both static, plus the legal placeholders the footer links to (`/terms`, `/privacy`
  and their `/es` twins, `noindex` until the texts are approved). Its code is
  `src/features/showcase/`; the routes only pick the language.
  - Its layout loads Plus Jakarta Sans (`siteFont` in `src/features/site/font.ts`:
    `next/font/local`, license beside the file in `src/features/site/fonts/`), as do the landing
    and the panel's shell.
  - App screens come from the typed manifest `src/features/showcase/media.ts`; the files are in
    `public/showcase/`. Only real captures of the app: no mockups, and an entry is a
    `placeholder` until its final footage replaces it (`media.test.ts` checks the files, their
    sizes and both languages' text alternatives).
  - Copy rules, on top of the root ones: no fee or take rate, no store badge or download link
    while the app is not in the stores, no form without a working endpoint
    (`showcase-page.test.ts` fails on a forbidden word in either language). Most FAQ answers
    reuse the mobile app's help texts; the others state only what the context doc states.
  - The site has one root layout, so `<html lang>` is `en` in the server's HTML of every
    route. A Spanish page wraps its content in `lang="es"` and `html-lang.tsx` sets
    `<html lang>` in the browser. A server-rendered `lang` needs a root layout per route group.
  - Keep its client JavaScript small: components are server components unless they need the
    browser, and a client component does not import `cn` (it would ship tailwind-merge).
    `pnpm --filter @jack/web check:bundle`, after a build, fails when the page's first-load
    JavaScript passes 150 KB gzip; CI runs it.
  - The hero is pinned for one and a half screens of scrolling (`hero.tsx`). Its three
    headline beats and the phone's screens follow the scroll (`hero3d/choreography.ts`); the
    browser's scrolling is never changed. `hero-motion.tsx` picks the mode
    (`hero3d/capabilities.ts`): reduced motion, no script or a short viewport get a plain hero
    (the `still` variant of `globals.css`); a low-end device or a slow connection get the CSS
    phone; others get the 3D phone (three.js). Its chunk is downloaded once the page is idle,
    but three.js is evaluated and WebGL set up only on the reader's first intent (a scroll, a
    touch, a key: `hero3d/load-triggers.ts`, `hero3d/scene-loader.ts`), both only for a
    pinned hero in a visible tab. Choosing the mode makes no WebGL context (too expensive at
    page start). It falls back to the CSS phone when WebGL 2 is missing or software-only, when
    its frames are slow (`hero3d/frame-probe.ts`, visible time only) or the GPU drops it.
    `check:bundle` fails when three.js reaches the first load, and measures the lazy 3D chunk
    against a 200 KB gzip budget. The phone is built in code, with no model file
    (`hero3d/MODEL.md`).
  - `SITE_URL` (optional, read at build time) gives the page its canonical, `hreflang` and
    Open Graph addresses; without it the page has none.
- The mascot is `src/features/mascot/mascot.tsx`: `<Mascot pose size title className>` with
  the poses `wave`, `point`, `celebrate`, `peek`, `thinking` and `tools`. Today's drawing is a
  placeholder; the final character replaces the drawing, not the props.
- `src/app/robots.ts` allows indexing only when `APP_ENV=production`.
- UI changes need screenshots at mobile and desktop width in the PR.

```sh
pnpm --filter @jack/web dev        # http://localhost:3000 (cp .env.example .env.local first)
# Panel login locally: run the API, create a staff account with
# `uv run python -m scripts.create_staff_user` (apps/api), open /admin/login.
pnpm --filter @jack/web typecheck  # next typegen + tsc
pnpm --filter @jack/web lint
pnpm --filter @jack/web test       # vitest
pnpm --filter @jack/web build
```
