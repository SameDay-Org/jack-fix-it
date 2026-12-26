# The operations panel's design language

The panel under `/admin` is a tool. BDC agents keep it open all day and read the same screens
hundreds of times, so it is judged on four things, in this order: **clarity** (what is this, what
state is it in), **speed** (nothing waits, the keyboard reaches everything), **density** (more
records on a screen, without crowding) and **calm** (nothing moves or shouts unless something
changed). Decoration that carries no information loses to all four.

It is the same brand as the app and the public site ([README](README.md),
[ADR 0008](../adr/0008-mobile-visual-language.md)): the same tokens, the same typeface, navy and
lime. The temperament differs. The site and the app are white bubbles, big radii and heavy
headlines; the panel is flat surfaces with hairlines, small radii and 14 px text.

This document is the reference for every panel page. The code is `apps/web/src/theme/panel.css`
(roles, elevation, motion), `apps/web/src/components/panel/` (the kit) and
`apps/web/src/app/admin/(panel)/` (the shell). `apps/web/src/theme/panel.test.ts` fails when the
tables below and the CSS disagree, when a role is a literal color, and when a pair falls under
its contrast bar.

## Type

One family, **Plus Jakarta Sans** (variable, 200 to 800, self-hosted: `features/site/font.ts`),
the same as the public site. Its digits are proportional by default, so every figure that
changes in place or lines up in a column is set in tabular numerals (`tabular-nums`).

| Style         | Classes                                         | Size / line height | Weight |
| ------------- | ----------------------------------------------- | ------------------ | ------ |
| Figure        | `text-2xl font-bold tabular-nums`               | 24 / 32            | 700    |
| Page title    | `text-xl font-bold tracking-tight`              | 20 / 28            | 700    |
| Section title | `text-base font-semibold`                       | 16 / 24            | 600    |
| Body          | `text-sm`                                       | 14 / 20            | 400    |
| Body, strong  | `text-sm font-semibold`                         | 14 / 20            | 600    |
| Caption       | `text-xs`                                       | 12 / 16            | 400    |
| Label         | `text-xs font-semibold tracking-wide uppercase` | 12 / 16            | 600    |

- One `h1` per page, in `PageHeader`. A title is a name, not a sentence.
- Running text has two weights, 400 and 600. 700 is for titles and figures; 800 is the wordmark.
- Nothing is smaller than 12 px. No italics. Sentence case everywhere; only Label is uppercase.
- Text is set left. In a table, numbers are set right and tabular; text is never centered.
- A paragraph is at most `max-w-prose` wide. A name that does not fit is cut with an ellipsis on
  one line (`truncate`) where rows must keep their height, and wraps (`break-words`) elsewhere.

## Spacing

A 4 px grid, and in practice six steps of it:

| Step | Tailwind | Use                                                           |
| ---- | -------- | ------------------------------------------------------------- |
| 4    | `1`      | Between a title and the line under it                         |
| 8    | `2`      | Between an icon and its label, between chips, between buttons |
| 12   | `3`      | Between the parts of a row                                    |
| 16   | `4`      | A row's and a small card's padding; the page gutter on phone  |
| 24   | `6`      | A card's padding; between the sections of a page              |
| 32   | `8`      | The page gutter from 768 px                                   |

Inside a component the steps are 4, 8 and 12; between components, 16 and 24. The only values off
the grid are the skeleton lines' (10 px tall with 3 px above and below, `my-0.75`), which exist to
occupy exactly a 16 px line of text, and grow with it on a wide screen.

### The page's width, and a wide screen

Every page sits in one box the layout draws around it (`PAGE_WIDTH`, `components/panel/detail.tsx`):
centred in the area beside the sidebar, as wide as that area up to 1680 px (`max-w-420`, which
grows with the page on a wide screen, below), with a gutter of
16 px on a phone, 32 px from 768 px, 48 px from 1440 px and 64 px from 1920 px (both a step bigger
with the page, below). A page never caps
its own root (`max-w-3xl` … `max-w-7xl`). A long message (a ticket's, a dispute's report, reply
or note) keeps a readable width inside it: `xl:max-w-prose`.

From 1440 px everything in that box is one step bigger (×1.0625), and again from 1920 px
(×1.125): the box redefines the spacing step and every type step (theme/panel.css, "Wide
screens"), so text, paddings, row heights, controls and icons grow together, and a loading view
with them. The sidebar and the top bar are outside the box and keep their size, so a sticky part
that stays under the top bar keeps `top-[3.5rem]`, not a spacing step. A column fixed in a
frame is a spacing step too (`w-144`, `--spacing(50)` in a grid), never a `rem`, or its text
would outgrow it. Not from 1280 px: there a page already fills the area beside the sidebar, no wider than at 1279 px,
and a bigger step or a wider gutter would take the room its columns need. Under 1440 px none of
this applies.

## Color

The panel adds no hue. Every role is a deck token (`apps/mobile/src/theme/tokens.json`, mirrored
in `globals.css`) or a mix of two of them, declared in `theme/panel.css` and used as
`bg-panel-raised`, `text-panel-muted`, `border-panel-line`. Panel code uses roles only, never a
token (`text-gray-500`) and never a literal.

### Roles

| Role                 | Hex       | Made from                  | Use                                                                          |
| -------------------- | --------- | -------------------------- | ---------------------------------------------------------------------------- |
| `panel-canvas`       | `#F7FBFC` | `gray-50`                  | The page behind everything                                                   |
| `panel-raised`       | `#FFFFFF` | `white`                    | What sits on the page: cards, the top bar, menus                             |
| `panel-sunken`       | `#F5F6F7` | 4% `navy-900` in `white`   | Pressed in: a hovered row, a table's header, a segmented control's track     |
| `panel-skeleton`     | `#E8EAEC` | 9% `navy-900` in `white`   | Placeholder blocks while a page loads                                        |
| `panel-line`         | `#E1E3E6` | 12% `navy-900` in `white`  | Hairline between surfaces (decoration: no contrast bar)                      |
| `panel-control`      | `#7B8692` | 52% `navy-900` in `white`  | The edge of a control: a field, a keycap                                     |
| `panel-ink`          | `#01172E` | `navy-900`                 | Text                                                                         |
| `panel-muted`        | `#484F57` | `gray-500`                 | Supporting text, labels, resting icons                                       |
| `panel-brand`        | `#5EB72B` | `green-500`                | The accent, as a fill: primary button, the open section's tab, the route bar |
| `panel-brand-ink`    | `#308127` | `green-700`                | The accent as text on light surfaces: links, focus rings                     |
| `panel-success`      | `#409C2C` | `success`                  | Success icon or dot                                                          |
| `panel-success-soft` | `#E8F5E1` | 14% `green-500` in `white` | Tint behind a success message, and a new row                                 |
| `panel-warning`      | `#EAA745` | `warning`                  | Attention fill, with ink on it: a due count                                  |
| `panel-warning-soft` | `#FAECD6` | 22% `warning` in `white`   | Tint behind a warning message                                                |
| `panel-danger`       | `#DF1C2C` | `danger`                   | Error text and icon, destructive actions                                     |
| `panel-danger-soft`  | `#FDEFF0` | 7% `danger` in `white`     | Tint behind an error message                                                 |
| `panel-info`         | `#0B2D49` | `navy-700`                 | Neutral information: text or icon                                            |
| `panel-info-soft`    | `#EEF0F2` | 7% `navy-700` in `white`   | Tint behind a neutral notice                                                 |
| `panel-nav`          | `#01172E` | `navy-900`                 | The sidebar                                                                  |
| `panel-nav-raised`   | `#0B2D49` | `navy-700`                 | The open or hovered section in the sidebar                                   |
| `panel-nav-ink`      | `#FFFFFF` | `white`                    | Text on the sidebar                                                          |
| `panel-nav-muted`    | `#B8BEC4` | 72% `white` in `navy-900`  | Resting sections and group labels on the sidebar                             |
| `panel-nav-line`     | `#25374B` | 14% `white` in `navy-900`  | Hairline on the sidebar                                                      |

### How the roles are used

- **One accent.** Lime (`panel-brand`) is the only accent on a screen, and it marks one kind of
  thing: where you are and the main action. On a light surface it is a fill with ink on it; as
  text it is `panel-brand-ink`.
- **States are not accents.** Green, amber and red appear only where a record is in that state.
  A screen with nothing wrong on it shows none of them.
- **Color is never the only signal.** A state has an icon or a word next to its color: the open
  section has a tab, a raised row and a heavier weight; a change has an arrow; an error has an
  icon and a sentence.
- **On a tint, the text is ink.** `brand-ink` and `danger` pass as text on the page and on a card
  only. On their own tints they fall under 4.5:1, so the text is `panel-ink` and the icon
  carries the state.
- **Amber is a fill.** It fails as text and as an icon on every light surface. It is a pill with
  ink on it, or a dot on the navy sidebar.
- **Hairlines are decoration.** `panel-line` and `panel-skeleton` are close to their surface on
  purpose (about 1.2:1 to 1.3:1); nothing depends on seeing them. The edge of a control is
  `panel-control`, which clears 3:1 on every light surface.

### Measured contrast

WCAG 2.1 ratios, computed from the roles above: 4.5:1 for text (AA), 3:1 for what must be seen
to use the interface (an icon that carries a state, a control's edge, a focus ring).

| Foreground        | Background           | Ratio   | Bar          | Use                                               |
| ----------------- | -------------------- | ------- | ------------ | ------------------------------------------------- |
| `panel-ink`       | `panel-canvas`       | 17.33:1 | 4.5:1 (text) | Body text on the page                             |
| `panel-ink`       | `panel-raised`       | 18.05:1 | 4.5:1 (text) | Body text on a card                               |
| `panel-ink`       | `panel-sunken`       | 16.68:1 | 4.5:1 (text) | Text on a hovered row                             |
| `panel-muted`     | `panel-canvas`       | 7.96:1  | 4.5:1 (text) | Supporting text on the page                       |
| `panel-muted`     | `panel-raised`       | 8.30:1  | 4.5:1 (text) | Supporting text on a card                         |
| `panel-muted`     | `panel-sunken`       | 7.67:1  | 4.5:1 (text) | Table headers                                     |
| `panel-brand-ink` | `panel-raised`       | 4.89:1  | 4.5:1 (text) | Links and positive figures on a card              |
| `panel-brand-ink` | `panel-canvas`       | 4.69:1  | 4.5:1 (text) | Links on the page                                 |
| `panel-brand-ink` | `panel-sunken`       | 4.52:1  | 4.5:1 (text) | A link in a hovered row                           |
| `panel-danger`    | `panel-raised`       | 4.84:1  | 4.5:1 (text) | Error text on a card                              |
| `panel-danger`    | `panel-canvas`       | 4.64:1  | 4.5:1 (text) | Error text on the page                            |
| `panel-ink`       | `panel-brand`        | 7.12:1  | 4.5:1 (text) | Primary button label                              |
| `panel-ink`       | `panel-warning`      | 8.69:1  | 4.5:1 (text) | The figure on a due badge                         |
| `panel-ink`       | `panel-success-soft` | 15.97:1 | 4.5:1 (text) | Text on a success tint                            |
| `panel-ink`       | `panel-warning-soft` | 15.50:1 | 4.5:1 (text) | Text on a warning tint                            |
| `panel-raised`    | `panel-ink`          | 18.05:1 | 4.5:1 (text) | The open tab of a list                            |
| `panel-raised`    | `panel-danger`       | 4.84:1  | 4.5:1 (text) | The words on a late timer                         |
| `panel-raised`    | `panel-brand-ink`    | 4.89:1  | 4.5:1 (text) | A primary button under the pointer                |
| `panel-ink`       | `panel-danger-soft`  | 16.14:1 | 4.5:1 (text) | Text on an error tint                             |
| `panel-info`      | `panel-info-soft`    | 12.37:1 | 4.5:1 (text) | Text on a notice tint                             |
| `panel-nav-ink`   | `panel-nav`          | 18.05:1 | 4.5:1 (text) | The open section, the wordmark                    |
| `panel-nav-ink`   | `panel-nav-raised`   | 14.13:1 | 4.5:1 (text) | The open section's name on its row                |
| `panel-nav-muted` | `panel-nav`          | 9.63:1  | 4.5:1 (text) | Resting sections, group labels                    |
| `panel-nav-muted` | `panel-nav-raised`   | 7.54:1  | 4.5:1 (text) | A hovered section                                 |
| `panel-brand`     | `panel-nav`          | 7.12:1  | 4.5:1 (text) | The wordmark's lime words                         |
| `panel-control`   | `panel-raised`       | 3.71:1  | 3:1 (UI)     | A field's edge on a card                          |
| `panel-control`   | `panel-canvas`       | 3.56:1  | 3:1 (UI)     | A field's edge on the page                        |
| `panel-control`   | `panel-sunken`       | 3.42:1  | 3:1 (UI)     | A keycap's edge on a hovered row                  |
| `panel-success`   | `panel-raised`       | 3.49:1  | 3:1 (UI)     | Success icon, the updated dot                     |
| `panel-success`   | `panel-canvas`       | 3.35:1  | 3:1 (UI)     | Success icon on the page                          |
| `panel-success`   | `panel-success-soft` | 3.09:1  | 3:1 (UI)     | Success icon on its tint                          |
| `panel-danger`    | `panel-danger-soft`  | 4.33:1  | 3:1 (UI)     | Error icon on its tint                            |
| `panel-brand`     | `panel-nav-raised`   | 5.58:1  | 3:1 (UI)     | The open section's tab, focus ring on the sidebar |
| `panel-warning`   | `panel-nav`          | 8.69:1  | 3:1 (UI)     | A due badge on the sidebar                        |
| `panel-warning`   | `panel-nav-raised`   | 6.81:1  | 3:1 (UI)     | A due badge on the open section                   |
| `panel-brand-ink` | `panel-sunken`       | 4.52:1  | 3:1 (UI)     | Focus ring on a hovered row                       |

### Pairs we do not use

Each of these falls under its bar, and each is a rule.

| Foreground        | Background           | Ratio  | Under        | Rule                                                                     |
| ----------------- | -------------------- | ------ | ------------ | ------------------------------------------------------------------------ |
| `panel-brand`     | `panel-raised`       | 2.53:1 | 4.5:1 (text) | Lime is never text or an icon on a light surface: a fill, or decoration  |
| `panel-warning`   | `panel-raised`       | 2.08:1 | 3:1 (UI)     | Amber is never text or an icon on a light surface: a fill with ink on it |
| `panel-brand-ink` | `panel-success-soft` | 4.33:1 | 4.5:1 (text) | Text on a tint is ink; the icon carries the state                        |
| `panel-danger`    | `panel-danger-soft`  | 4.33:1 | 4.5:1 (text) | Text on a tint is ink; the icon carries the state                        |
| `panel-danger`    | `panel-sunken`       | 4.47:1 | 4.5:1 (text) | Error text sits on a card or the page, not on a hovered row              |
| `panel-nav-ink`   | `panel-brand`        | 2.53:1 | 4.5:1 (text) | No white text on lime: ink on lime                                       |

## Elevation

Two levels, and a border comes before a shadow.

| Level       | Looks like                                | Used for                                                        |
| ----------- | ----------------------------------------- | --------------------------------------------------------------- |
| 0, the page | `panel-canvas`                            | The page                                                        |
| 1, raised   | `panel-raised` with a `panel-line` border | Cards, rows, the top bar. No shadow.                            |
| 2, overlay  | Level 1 plus `shadow-panel-overlay`       | What floats over the page: a menu, a toast, a dialog, a tooltip |

There is no third level and no shadow of another size. What blocks the page (the drawer, a
dialog) also puts a scrim under itself: `panel-ink` at 50%. The sidebar is not an elevation; it
is the one dark surface, beside the page.

## Radius

| Token  | Size | Used for                                                      |
| ------ | ---- | ------------------------------------------------------------- |
| `xs`   | 6    | Keycaps, tooltips, skeleton lines                             |
| `sm`   | 12   | Controls: a navigation item, a field, a button                |
| `md`   | 16   | Containers: a card, a menu, a dialog, a toast, an empty state |
| `pill` | full | Badges, chips, avatars, a segmented control                   |

`lg` (24) and `xl` (32) are the bubbles of the site and the app; the panel does not use them. A
shape inside a container never has a larger radius than the container. `xs` exists only in the
panel: the deck's smallest radius is too round for a 20 px keycap.

## Iconography

- **One set, one stroke:** `lucide-react`, at its 2 px stroke. Never a filled or two-tone
  variant, never an emoji, never an image used as an icon.
- **Two sizes:** 20 px (`size-5`) in the navigation and in a button that is only an icon; 16 px
  (`size-4`) on a line of text.
- **An icon takes the color of its text** (`currentColor`), except where it carries a state.
- **No tile behind an icon.** The one circle in the panel is the account's initials.
- An icon beside its label is `aria-hidden`. A button that is only an icon has an `aria-label`
  and a 48 px box on a phone (40 px from 1024 px).

## Density

| Density       | Row height                | Table cell (vertical) | Use                                              |
| ------------- | ------------------------- | --------------------- | ------------------------------------------------ |
| `comfortable` | 64 px at least            | 14 px                 | Records read one at a time: a queue, a list      |
| `compact`     | 48 px, 40 px from 1024 px | 8 px                  | Reference data scanned by column: a table, a log |

`comfortable` is the default. A row holds a title and one muted line under it, never three
lines; what does not fit belongs to the record's own page. Whatever is touched is 48 px tall
below 1024 px, where the pointer may be a finger.

## Motion

Motion says that something changed: the page, a row, a figure. Nothing moves to decorate.

| What               | Run                                                                              | It says                      |
| ------------------ | -------------------------------------------------------------------------------- | ---------------------------- |
| Route progress bar | Appears after 120 ms, creeps to 86% in 9 s, completes and fades in 300           | The next page is on its way  |
| Page enter         | 180 ms, fade and a 4 px rise                                                     | This is a new page           |
| Skeleton sheen     | 1.6 s loop                                                                       | This is loading, not empty   |
| New row            | 1.6 s: fades in on `success-soft`, the tint drains                               | This row was not here before |
| Row opens          | 180 ms: a row that arrives on the home board makes its room, tinted as a new row | This row was not here before |
| Row closes         | 180 ms: a row that left the home board fades and gives its room back             | This row is gone             |
| Count              | 320 ms, from the old figure to the new                                           | This figure changed          |
| "Updated" dot      | 700 ms ring                                                                      | The data was just read again |
| Drawer, rail       | 200 ms                                                                           | Where the sidebar went       |
| Menu, toast        | 180 ms, as the page enter                                                        | This just appeared           |

- **Nothing waits for an animation.** A click during a run works; the bar never holds a page
  back; a page that arrives within 120 ms shows no bar at all.
- **CSS only.** Runs are keyframes and transitions in `theme/panel.css`. The count is the one
  exception: a `requestAnimationFrame` loop that writes a text node.
- **Transform and opacity.** A run never changes layout, so nothing reflows around it. One
  exception, on the [home board](#the-home-board): a row that arrives or leaves while the board
  is open runs on its own height for 180 ms, so the rows under it move with it and do not jump.
  The browser measures the row; the board hands that height to the two keyframes
  (`--panel-row-height`).
- **One curve** (`--ease-panel`), and 200 ms at most for whatever answers an action. Longer runs
  are ambient: the sheen, the new row's tint, the bar.
- **Skeletons hold the layout.** A skeleton line is as tall as its text line, a skeleton row as
  its row, and a loading view is its page's own frame ([Skeleton](#skeleton)), so the content
  lands where its placeholder was (no layout shift).
- **Reduce Motion turns all of it off.** One rule in `theme/panel.css` removes every animation
  and transition inside the panel, so a component cannot forget it. Keyframes define only where
  a run starts, so without it an element is simply in its final state. `Count` asks
  `matchMedia` and writes the new figure at once. The row that closes is the one run with an
  end (the row is gone): under Reduce Motion the board takes it away at once and keeps nothing.

## The shell

```
1024 px and up                                Below 1024 px

┌──────────┬──────────────────────────────┐   ┌──────────────────────────┐
│ Jack Fix │ Queue › JF-000124  ● 2 min ⌨ │   │ ☰  Queue › JF-0001… ⌨ AS │
│ It       ├──────────────────────────────┤   ├──────────────────────────┤
│          │                              │   │                          │
│ WORK     │  Page                        │   │  Page                    │
│ ▌Queue   │                              │   │                          │
│  Home    │                              │   │                          │
│ PEOPLE   │                              │   │                          │
│  Pros    │                              │   └──────────────────────────┘
│ INSIGHT  │                              │   The sidebar is a drawer over
│  KPIs    │                              │   the page, opened by ☰.
└──────────┴──────────────────────────────┘
 240 px, or a 64 px rail of icons
```

- **Sidebar** (navy, the panel's one dark surface). From 1024 px it is 240 px wide, or a 64 px
  rail of icons with the section's name as a tooltip; the choice is kept in the `jfi_rail`
  cookie, read on the server so the page never draws at the wrong width. Below 1024 px it is a
  288 px drawer over a scrim: a modal dialog that keeps the focus inside it, closes on Escape,
  on the scrim and on choosing a section, and gives the focus back to the button that opened it.
- **Navigation** in three groups by what the section is for. **Work:** Home, Queue, Follow-ups.
  **People:** Pros, Support, Disputes and, for an admin only, Agents. **Insight:** KPIs. A record
  belongs to its section: a request's card marks Queue. An agent sees the sections their
  permissions open (#726); the others have no link and no key.
- **The open section** has a lime tab on its edge, a raised row and white semibold text, and
  `aria-current="page"`.
- **Badges** are live counts: an amber pill with the figure in ink, read to a screen reader as a
  sentence ("3 due today"); a dot on the rail. A badge with nothing to count renders nothing,
  not a zero. Follow-ups has its own on every page (the reader's, due today). Home, Queue,
  Pros, Support and Disputes get theirs from the [home board](#the-home-board) while it is
  open, and lose it when it is left. Agents and KPIs have none.
- **Top bar** (56 px, stays at the top): the drawer's button below 1024 px, the breadcrumbs
  (the section, then the record when the page names one), the "updated" indicator when the page
  says when it read its data (from 640 px), the keyboard button that opens the list of shortcuts, and the
  account menu (name, email, role, language, the shortcuts' switch, log out). The bar has no
  title of its own: the last breadcrumb is the page's name in the bar, and the page's
  `h1` is in `PageHeader`.
- **Overlays stack.** The list of shortcuts is a modal dialog at the frame's top level, so it
  can open over the drawer or over the account menu. Escape closes the one on top and nothing
  else: what is under it stays open, and the focus goes back to what opened the one that
  closed. An overlay that listens for Escape or for a click outside stands down while a dialog
  is open over it (`dialog[open]`).
- **Language** is the account's own (`PATCH /v1/auth/me`), so it follows the staff member to any
  browser.
- **A page fills the bar's slots** by rendering `<PanelCrumb label={record.public_code} />` and
  `<PanelUpdated at={now.toISOString()} />` from `components/panel/shell-slots`. `PanelUpdated`
  is rendered only for a reading that succeeded. "2 minutes ago" is counted on the reader's own
  clock from when the reading arrived, so a clock that is off does not age it.
- **A page that keeps itself current** in the browser (the home board) also says how that is
  going, with `<PanelUpdated at={…} live="live" />` or `live="reconnecting"`. The indicator is
  then on the bar at every width, a phone included, with a word: **Live** beside the green dot,
  or **Reconnecting**, in ink, beside an amber dot that does not pulse, from the first read that
  fails until one succeeds: what shows may be old. "Updated 2 minutes ago" is its tooltip and
  what a screen reader is told; the word is a `role="status"`, so a change of it is announced.
  The bar stays at the top, so the sign is in view wherever the page is scrolled.

### Keyboard

| Keys               | Does                  |
| ------------------ | --------------------- |
| `g` then `h`       | Home                  |
| `g` then `q`       | Queue                 |
| `g` then `f`       | Follow-ups            |
| `g` then `p`       | Pros                  |
| `g` then `s`       | Support               |
| `g` then `d`       | Disputes              |
| `g` then `a`       | Agents (an admin)     |
| `g` then `k`       | KPIs                  |
| `?`                | The list of shortcuts |
| `Esc`              | Closes what is on top |
| `Tab`, first press | "Skip to content"     |

After `g` the sidebar shows each section's key for 1.5 s (on the rail, beside each icon). A
shortcut never fires while typing (a field, a text area, a select, an editable region), with
Ctrl, Alt or Cmd held, or on a key held down. Focus is always visible: a 2 px ring,
`panel-brand-ink` on light surfaces and `panel-brand` on the sidebar.

**The switch.** `g` and `?` are character keys, so they can be turned off (WCAG 2.1.4):
"Keyboard shortcuts" is a switch (`ShortcutSwitch`) in the list itself and in the account menu.
It is on at first. Off, no key does anything and none is taken from the page, from the very
next key: a `g` already pressed is forgotten. The choice is kept in the `jfi_keys` cookie, as
the rail's is, so the server draws the right state and it survives a reload. The switch says
its state in words beside the track (On, Off), and the sentence under it is a `role="status"`,
so a screen reader hears the change. The top bar's keyboard button (`HelpButton`) opens the
list with the pointer or with Tab: it is the way to the list, and to the switch, when the
shortcuts are off.

### Accessibility

- Landmarks in reading order: the skip link, the sidebar with its `nav`, the top bar (`header`),
  `main`. The breadcrumbs are a second, named `nav`.
- Loading: the page's frame is `aria-busy`, the skeletons are hidden from a screen reader, and
  one `role="status"` sentence, for a screen reader only (`sr-only`), says what is loading.
- Toasts land in live regions that are always in the page: a success in `role="status"`, an
  error in `role="alert"`.
- 48 px touch targets below 1024 px. Nothing depends on hover: the rail's tooltips repeat a name
  the link already has.

## The kit

`apps/web/src/components/panel/`. Server components unless marked; none takes a color.

### PageHeader

The top of a page: its `h1`, a sentence, and the page's actions.

```tsx
<PageHeader
  title={t("admin.followups.title")}
  description={t("admin.followups.subtitle")}
  actions={filters} // the page's own controls, if it has any
/>
```

### Stat

One figure with its name. A whole number runs to its new value; any other number, and a
formatted value (money, a duration), is shown as given. `delta` is the change, worded by the caller; `tone` says how to read it and
picks its icon (`neutral`, `positive`, `negative`, `warning`).

```tsx
<Stat label={metric.title} value={metric.count} locale={locale} />
<Stat label={metric.title} value="82%" locale={locale} delta={metric.change} tone="positive" />
```

### ListRow

One record in a `<ul>` or `<ol>`: a title, a muted line, and slots before and after. With `href`
the whole row is one link, named by the title. `density` is `comfortable` or `compact`. A name
that does not fit is cut with an ellipsis; with `wrap` it runs on to the next line, for a work
list where nothing may be hidden (the queue).

```tsx
<ul className="rounded-md border border-panel-line bg-panel-raised">
  <ListRow
    href={`/admin/pros/${pro.id}`}
    title={pro.name}
    meta={pro.trade}
    trailing={<Badge>{status}</Badge>}
  />
</ul>
```

### EmptyState

A list with nothing in it: what is missing, one sentence, at most one action. Set left, like
everything else.

```tsx
<EmptyState title={t("admin.followups.empty.today")} />
```

### ErrorState

Data that could not be read, said once where it would be: one sentence and at most one way on
(a retry, the way back). The box of an `EmptyState`, announced as an alert; the icon carries
the state and the words stay ink.

```tsx
<ErrorState title={t("admin.queue.loadError")} action={<Link href={href}>{retry}</Link>} />
```

**No access** is neither (#726, `NoAccess` in `app/admin/(panel)/no-access.tsx`): the page's heading,
an `EmptyState` with a padlock that says an admin can give access, and the way to the panel's home.
No retry, no filter, nothing else of the page. A control that asks for another permission than its
page is left out, and one sentence says why.

### Badge

What a record is, in two or three words: a pill of caption type. `tone` says how to read it,
and the words always say it too: `neutral` (a fact with no call to act), `info` (under way),
`success`, `warning` (waits on the team: the amber fill, ink on it), `danger` (late or failed:
the red fill, the one place white sits on a state) and `urgent` (flagged for speed: the red
tint, with an icon in `text-panel-danger`). `BADGE` and `BADGE_TONE` are the same box and
tones for what is not a `Badge` (the queue's running timer).

```tsx
<Badge tone="warning">{t("admin.queue.status.received")}</Badge>
```

### Button and fields

`Button` is 48 px tall where the pointer may be a finger and 40 px from 1024 px, with a
control's radius: `primary` for the one action a screen is for (the accent as a fill, ink on
it), `secondary` (the default) for every other. `buttonClass()` gives a link the same box.
`Input`, `Select`, `Textarea` and `Label` (`field.tsx`) share a field's box: the control edge
on a raised surface, the same two heights, and 16 px type under 1024 px so a phone does not
zoom in on focus.

```tsx
<Button type="submit" variant="primary">{t("admin.queue.filters.apply")}</Button>
<Link href={href} className={buttonClass()}>{t("admin.queue.filters.clear")}</Link>
```

### Switch

Something that counts from the press, with no form around it: its name, its state in words and the
track. What it means goes under it. While a change is being saved it shows what was asked for, says
"Saving…" and is `aria-disabled`; refused, it goes back, with the reason under it.

```tsx
<Switch checked={on} label={name} state={on ? text.on : text.off} aria-describedby={hint} />
```

### Skeleton

Placeholders with the box of what they stand for: `SkeletonLine` (a line of text of a given
size), `SkeletonStat`, `SkeletonRow` (a `ListRow` of the same density), `SkeletonTableRow` and
`SkeletonCard`; `Skeleton` is a bare block. Two hold the place of words that are known before
the data is, by having them in it, unseen: `SkeletonWords` (a label, a heading, a sentence: a
bar as wide as the words, which wraps where they will, in either language) and
`SkeletonControl` (a tab, a filter, a button: the whole box, as wide as its label makes it).
Every `loading.tsx` is built from them.

A loading view is its page's frame, at any width:

- **The page's own column and order**: the same outer classes, the same gaps, every block the
  page stacks above its data, including the ones only a phone or only an admin gets.
- **The page's own words** where it has them before the data: its `h1` and its sentence in
  `PageHeader`, its section headings, its tabs' and columns' names (unseen, in `SkeletonWords`
  and `SkeletonControl`). The sentence that says "loading" takes no room: `sr-only`.
- **A client control that takes room** (the KPIs' range) is the real one, `invisible` and
  `inert`, under a gray card: the same box by construction.
- **Rows in the shape of a row**: a table from 1024 px and cards under it when the page does
  that, with the page's own grid. Only what the record itself says is a guess: how long a note
  is, how many rows there are.

```tsx
export default async function Loading() {
  return (
    <div aria-busy="true" className="flex flex-col gap-6">
      <PageHeader title={t("admin.disputes.title")} description={t("admin.disputes.subtitle")} />
      <p role="status" className="sr-only">
        {t("admin.disputes.loading")}
      </p>
      <div aria-hidden className="flex flex-wrap gap-2">
        {DISPUTE_FILTERS.map((value) => (
          <SkeletonControl key={value} className={PILL}>
            {t(`admin.disputes.filter.${value}`)}
          </SkeletonControl>
        ))}
      </div>
      {/* ...then the rows, in the page's own shape at each width */}
    </div>
  );
}
```

Each page's test compares its loading view's boxes with the page's (`loading-test-helpers.ts`),
and the frame is measured in a browser against the loaded page at 390 and 1280 px, in both
languages, before a loading view ships.

### Toast (client)

A short message about what just happened. The shell renders `<Toaster />` once; anything in the
browser calls `toast`. A success leaves after 5 s; an error stays until dismissed.

```tsx
import { toast } from "@/components/panel/toast-store";

// `text` holds the page's words, passed down from its server component.
toast("success", text.saved);
toast("error", text.failed);
```

### Kbd

A key as a keycap, for a shortcut hint; `tone="nav"` on the sidebar.

```tsx
<Kbd>g</Kbd> {t("admin.shell.shortcuts.then")} <Kbd>q</Kbd>
```

### Count (client) and LiveRows (client)

`Count` is a whole number that runs to its new value, in tabular numerals (a number with
decimals changes at once); `Stat` and the badges use it. `LiveRows` is a list element (`ul`, `ol` or `tbody`) that marks the rows which arrive after
the page did, so they fade in; the rows themselves stay server components.

```tsx
<Count value={due} locale={locale} />

<LiveRows className="flex flex-col gap-2">
  {requests.map((request) => (
    <RequestRow key={request.id} request={request} />
  ))}
</LiveRows>
```

## A work list

The queue is the pattern (`app/admin/(panel)/queue/`); the other lists follow it (#781, #782).
The shared boxes are the kit's
(`components/panel/work-list.tsx`: `ListTabs`, `ListFact`, and the classes a page and its
loading view share), and its bar is `WorkBar` (`components/panel/work-bar.tsx`).

- **Tabs** are chips in the list's own order, each with its count as a plain tabular figure
  (a count of zero is a fact here, so it shows; a count the API does not give is left out). The
  open one is filled with ink. They wrap; none hides behind a scroll. Where the tabs are a
  list's only filter, they are its toolbar.
- **The filters are a toolbar** that stays under the top bar while the list scrolls. From
  1024 px it is one line of fields with the primary button at its end. On a phone it is one
  button that opens the fields and says how many filters are applied; the fields are hidden,
  never taken away, so what was typed stays.
- **The toolbar stays put only while it leaves the list most of the screen**: at most 40% of
  the screen's height (`STICK_SHARE`). Taller (the fields open on a short screen, tabs wrapping,
  the page zoomed in), it is an ordinary block that scrolls away with the page and covers
  nothing. If that happens where it was stuck, it is brought back into view under the top bar.
- **A row says its facts in one order**: who and what, status, time (a deadline, an age), who
  holds it. From 1024 px the facts are columns of a fixed width under a header that names them
  for the eye; under that each request is a card with the same facts, each with its name
  beside it. The names are in every row for a screen reader at any width.
- **The whole row is the link** (`ListRow`), one Tab stop per record, and nothing else in the
  row takes the focus. A row that takes the focus is scrolled clear of the bars that stay at
  the top, so going up the list never lands under them (WCAG 2.4.11): the page's scroll padding
  is the top bar's height, and the toolbar measures itself and gives its height to the rows'
  scroll margin (`--work-bar`, zero while it scrolls away).
- **Where a record has no page of its own** (the team, #857), the row is no link. It ends in one
  button, still one Tab stop per record, that opens under the row what can be done; each step
  there says what it does and asks again, and Escape gives the focus back to the button.
- **Long values wrap** (`wrap`): a name of 80 characters makes its row taller, never wider.
- **Nothing to show** is an `EmptyState` with the action that helps (clear the filters, back
  to the start); **nothing read** is an `ErrorState` with a retry, and the tabs and the
  filters stay.

## A record's page

The request card is the pattern (`app/admin/(panel)/requests/[requestId]/`); the pro and dispute
pages follow it (#781). The frame is the kit's (`components/panel/detail.tsx`).

- **A back link** to the record's list (`BackLink`), 48 px tall to a finger.
- **A header** (`PageHeader`): the record's name as the page's one `h1`, its badges under it.
- **Key facts** on one surface, a name over each value, as many across as fit (`KEY_FACTS`).
- **The actions in one place**: from 1280 px two columns (`COLUMNS`), the work on the left and
  what is read beside it on the right; under that, one column in the markup's order, which is
  the order the work asks for. The request card puts its actions first (`ACTIONS`, then
  `PARTS`, with `ASIDE` beside them); a pro's decision comes after the documents it reads. A
  money or destructive action keeps its own confirmation.
- **Each part is a `Section`**: its heading names it for a screen reader, then its content on
  one raised surface (`PANEL`, or `ROW`s on a `SURFACE`). Nothing is boxed inside a box; an empty
  part is one muted sentence (`Nothing`).

## The home board

The panel's home (`/admin`, #778) is a board of what waits: the reader's three numbers, then a
card per work area. It is drawn on the server and then keeps itself current in the browser,
every 10 s, without the page being read again.

- **Order.** Cards that hold an urgent row come first, the API's order inside each group. The
  order on screen holds while the pointer is over the cards or the keyboard's focus is in one:
  nothing moves under the reader. The new order is drawn when they leave.
- **A card past its target says so in its head.** A card can be first for a row further down
  than the five it shows (the tickets open newest first). So when its oldest row has waited
  past the card's target, the head's line ("Waiting longest: 2 days") is drawn in ink, behind
  the Urgent marker's sign, and ends with "Overdue". Never by colour alone.
- **Requests to reassign** is an admin's card (#945): open requests held by an agent who may no
  longer work them, or whose account is off. Each row says who holds it and opens the request,
  where an admin releases it. Home's total counts them, so the board has to show them.
- **What moves when a read brings news.** A count runs to its new figure (`Count`). A row that
  arrives opens and is tinted as a new row; a row that left closes where it was, out of reach
  (`inert`), and is then taken away (Motion, above). A card does not animate to a new place.
- **Ages** ("12 min ago", "Waiting longest: 3 h") are counted from the board's own clock, and
  go on counting every 30 s between two reads and while reads fail. A row turns `Urgent` when
  its time comes, without waiting for the API to say so.
- **The sign** is the top bar's indicator: Live, or Reconnecting when the last read failed or
  the browser is offline. A read that fails never blanks the board: the last one stays.
- **After a read that fails** the next one comes a minute later, not ten seconds. One exception:
  a read that met the session's "busy" page (its renewal did not answer in time) is tried
  again once at the usual pace, inside the API's reuse grace for the old token; a minute later
  that token would end the session (#844). The usual pace plus the API timeout has to stay
  under that grace for this to hold (10 s + 5 s under 30 s as shipped). A turn that asked
  nothing, the browser being offline, is not that try.
- **The tab's title** says what waits, `(7) John Got It Operations`, and blinks once when
  another version arrives while the tab is hidden.
- **The sidebar's badges** show the board's counts while it is open: Home what waits in all
  (the title's figure), and Queue, Pros, Support and Disputes what their own card counts, each
  read to a screen reader as a sentence ("3 requests waiting"). They are the board's own
  figures: nothing reads for them, so they go when the reader leaves the board, and no other
  page shows them. Follow-ups keeps its own.
- **A screen reader** is told what waits when the total changes ("8 things need you."), in one
  polite live region, at most once every 10 s; never as the board opens.
- **Reduce Motion:** no run of a count, no row opening or closing, no tint, no blink. What a
  read brings is simply there, and a row keeps its `New` or `Urgent` marker.

## What we do not do

- No gradient on a card, a button or a background. (The one gradient in the panel is the
  skeleton's sheen, and it says "loading".)
- No emoji as an icon.
- No icon in a colored circle or tile on every card.
- No more than one accent color on a screen. States are not accents: they appear with the state.
- No centered text in a table, and no centered empty states.
- No decoration that carries no information: no illustration, no divider that divides nothing,
  no shadow to make a card "pop".
- No lime or amber text on a light surface, and no white text on lime.
- No colored text on a colored tint: on a tint the text is ink.
- No third elevation, and no shadow on what does not float.
- No animation longer than 200 ms in answer to an action, and none that must end before the next
  click works.
- No spinner where the layout is known: a skeleton with the layout's shape.
- No zero in a badge, and no "0 results" where an empty state belongs.
- No color named in a component: a role, or it does not ship.

## Not yet

- **Dark mode** is out of scope (as in the app, [README](README.md)). The roles are the place to
  add it: a second set of values for the same names, and no component changes.
- **Page contents** move to this language page by page (#780, #781, #782). Until a page has
  moved, its content keeps its earlier styles inside the new shell.
