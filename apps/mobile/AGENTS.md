# apps/mobile

Expo SDK 58 (React Native 0.88, React 19.3), Expo Router with routes in `src/app/`,
TypeScript, NativeWind 4 (Tailwind 3.4). One app with customer and pro modes. Root `AGENTS.md`
rules apply.

- Native modules go in with `npx expo install <pkg>` so versions match the SDK. A new native
  module needs a new EAS dev build (steps below): write "Needs new dev build" under Risks /
  follow-ups.
- Styling: NativeWind `className`. Tokens are the deck palette, radius and type scales from
  `docs/design/README.md`, held in `src/theme/tokens.json` and mapped by `tailwind.config.js`
  (`bg-navy-900`, `rounded-lg`, `text-headline`), provisional until the design system (D2.1,
  #18). Spacing is Tailwind's scale on a 4-pt grid (`metro.config.js` sets rem 16). The bubble
  shadow and continuous corners come from `src/theme`. Third-party components need `cssInterop`
  before `className` works on them.
- Screens: every route renders inside `Screen` (`src/components/ui`), the one owner of the
  status-bar style (`bar="hero"`: light icons over navy-900; `bar="light"`: dark icons over
  gray-50) and of the top safe-area backdrop, which stays outside scrolling content. The root
  layout mounts no `StatusBar`, and ESLint rejects `expo-status-bar` or safe-area view imports
  in `src/app` (`eslint.config.js`).
  A keyboard form inside `Screen` uses `KeyboardAvoidingView` with `behavior="padding"` on
  both platforms (edge to edge, the Android window never resizes) and
  `keyboardVerticalOffset={insets.top}` (it measures from the content area below the backdrop).
- Welcome's panel (#148): the white bubble rises into Role or Login (`usePanelTransition`,
  `src/features/auth`): a UI-thread transform over `motion.panelRiseMs`, corners and color
  easing into the page, the hero dimming by `motion.panelHeroDim`. Welcome prefetches both
  routes at rest; pushed with `from: "welcome"`, they take `risenFromWelcome`'s options (Android:
  a transparent modal pushed as the rise starts, so Welcome keeps painting under it both ways;
  iOS: `fade`, pushed as it ends). `useContentTransition` hands off through `panelHandoff` (scoped to the `(auth)` layout by
  `PanelHandoffProvider`, so a sign-in takes it away and the next Welcome starts at rest): the
  screen fades in only once laid out, shown by the stack and the panel risen, mirrors the panel's
  status bar until then, focuses the title, and fades out before back (hardware back only while
  focused). Reduce Motion: a crossfade over Welcome.
- Routing (D5.3, #33): `src/app/(auth)` holds welcome, role, sign-up and login; `src/app/(app)`
  holds the signed-in screens. `SessionGate` (`src/features/auth`) is the one gate: `restoring`
  keeps the native splash, `restoreFailure: "offline"` shows the offline screen, and
  `Stack.Protected` guards send `signedIn` to `(app)` and everyone else to `(auth)/welcome`,
  deep links included. A signed-in account with `terms_required` (#673) gets `TermsGate` in
  place of the `(app)` stack until it accepts the documents in force or logs out; deep links and
  push taps wait behind it, and an account still on its sign-up flow never sees it. Routes stay
  thin: screens, form hooks and error mapping live in `src/features/auth`, and screen tests live
  there too (never under `src/app`).
- Phone verification (D5.3 OTP, #138): `src/app/(app)/verify-phone` (number, then `code`),
  screens and hooks in `src/features/phone`. A US (+1) or Brazilian (+55) number, the code
  picked on the step (default `EXPO_PUBLIC_PHONE_COUNTRY_CODE`), sent as E.164; the code in the
  kit's `CodeInput` (one-time-code autofill), auto-submitted at 6 digits, resend after
  `EXPO_PUBLIC_OTP_RESEND_SECONDS`. The number travels in the flow store, never in a route. A sign-up lands on it with "Skip for now"; home offers it until verified.
- Customer home (D8.1, #43): `/` (`HomeScreen`, `src/features/home`) shows customers
  `CustomerHomeScreen` (navy hero: headline + support line, over a 2-column grid of square
  `CategoryCard`s (#208: side from the measured row, icon tile + name, a reserved name slot so the
  card-shaped skeletons never jump) from `useCategories`: one load per session, no silent retries)
  and everyone else `HomePlaceholderScreen` until #38. Every request starts from a card (#232)
  through `startRequest(slug)` (`src/features/request`, a vanilla Zustand draft; never the route),
  which pushes `/request/new` (placeholder until #45). Every home opens the phone step after a
  sign-up through `useOpenPhoneStepAfterSignUp`.
- Tab shell (D18, #213): `src/app/(app)` is a Stack anchored on `(tabs)` (Home, History,
  Account; `src/features/tabs`, `src/features/history`, `src/features/account`). The kit's
  `TabBar` floats over the tab roots, which drop the `Screen` bottom edge, pad
  `useTabBarInset()`, pass `ownsStatusBar={useIsFocused()}` and call `useScrollToTop` for a
  reselect. Flows pushed from a tab are `(app)` screens outside `(tabs)`, so they cover the bar
  and Back returns to the tab; hardware Back on History or Account goes to Home.
- Launch intro (D18, #147): every start draws `LaunchIntro` (`src/features/launch`) over the
  gate: the navy hero with `WordRotator` (`src/components/ui`) rolling the headline's verb on
  the UI thread, width tweened so the sentence never jumps, one static screen-reader label, tap
  to skip, crossfade under Reduce Motion. It lifts the native splash (plain navy-900, set in
  `app.config.ts`, a dev-build change) when its first frame is final, runs for one word cycle
  (`motion.launchMinMs`) and never past `motion.launchMaxMs`; the gate shows the static hero
  while restoring. Timings are `motion.*` tokens.
- Liquid Glass: only through `GlassSurface` (`src/components/ui`): `tone` light | dark,
  `shape` pill | xl | lg, `interactive`. Native `GlassView` on iOS 26+ when
  `isLiquidGlassAvailable()` and Reduce Transparency is off (live, `useReduceTransparency`);
  otherwise a solid token surface with the same shape (opaque white with the bubble shadow, or
  solid navy-700); while the preference is still unknown it renders the solid surface too.
  Controls layer only, never content cards; ESLint rejects `expo-glass-effect` anywhere else
  (ADR 0008).
- Sheets: a route presented with `sheetOptions(detents)` from its Stack (`<Stack.Screen name="x"
options={sheetOptions([0.5, 0.95])} />`, or `"fitToContents"`), rendering `SheetContent`
  (title, body, actions; safe area and keyboard handled). With `"fitToContents"` the route also
  passes `fitToContents` to `SheetContent`: the sheet takes the content's height, and Android
  hides a fit-to-contents sheet whose root fills. Native form sheet: system glass on iOS 26+,
  same detents on Android. No sheet library.
- Toasts: `showToast({ message, tone })` from anywhere; one at a time, `motion.toastMs` long,
  rendered by the `ToastHost` the root layout mounts. Dismiss text is `common.dismiss`.
- Data: TanStack Query for server state, Zustand for small client state. API types come from
  `@jack/shared`.
- API layer (`src/api`, D5.4): the app reaches the API only through `apiGet(path)` and
  `apiPost(path, body)`, with `{ auth: true }` for signed-in requests. Paths are the OpenAPI keys
  from `@jack/shared`, never URLs; bodies and responses are typed from them. Errors are
  `ApiError(status, code)`, `NetworkError` (offline or past `EXPO_PUBLIC_API_TIMEOUT_MS`) and
  `SessionExpiredError`. The session (`useSession`, `login`, `register`, `logout`,
  `restoreSession`) keeps the refresh token in `expo-secure-store` and the access token in
  memory only, refreshes single-flight and retries a `401 invalid_token` once. Async auth work
  carries a session generation: a result from before a sign-in or sign-out is discarded
  (`SessionExpiredError` with reason `superseded`). A sign-out is a barrier: it clears memory
  and the Query cache before its first await, and auth work started while it is in flight is
  refused as `superseded`; a newer sign-in is not held by it. A sign-out that cannot delete the
  stored token rejects with `LocalCleanupError` and sets `cleanupPending`; restore retries the
  delete and never signs in from that entry. A logout records a sign-out intent on the device at
  the press (#768: the stored session's generation, no token copy), cleared with the token; a
  start that finds one finishes that logout (its `beforeSignOut` tasks, the delete, the revoke)
  before anything is shown, and until then only that logout refreshes the session. A sign-in
  writes its token, then its generation (the commit), then deletes an old intent. Keep that
  order: a sign-in that fails or is cut off before the commit leaves the stored token under the
  intent, so it never brings back the account that logged out. An intent only ever ends the
  session it was created for: `record` is bound at the press, and a sign-in stored before its
  turn in the store's queue drops it. Cancelled
  callers send nothing, even after a shared refresh. Never log a token. ESLint rejects `fetch` and `expo-secure-store` outside `src/api`.
- Media (D6.2, #130): `useMediaUpload({ purpose })` (`src/features/media`) picks from the
  camera (photos only, after `requestCameraPermissionsAsync`; refused shows
  `MediaPermissionNotice` with "Open settings") or the system photo picker (no permission;
  videos only for `request_media`), prepares each file and uploads it, one at a time, keeping
  items with status, progress, key, retry and remove. `prepareMedia` always re-encodes images as
  JPEG (long edge `EXPO_PUBLIC_IMAGE_MAX_EDGE`, quality `EXPO_PUBLIC_IMAGE_QUALITY`), so EXIF and
  GPS never leave the phone; videos go as they are, checked against
  `EXPO_PUBLIC_UPLOAD_MAX_VIDEO_BYTES` with the size from the file's metadata (`localFileSize`,
  never the picker's size, never a read); a size it cannot find is refused (`sizeUnknown`).
  `uploadMedia` (`src/api/upload.ts`) asks `POST /v1/uploads` for a URL signed for the exact type
  and that size, then PUTs the file to exactly that URL with exactly its headers and never the
  bearer token, through expo-file-system's native upload task (`src/api/nativeUploadTask.ts`, the
  handle its `UploadTask` wraps: streams from disk on both platforms, true progress, a cancel that
  stops the request); never `fetch(uri).blob()` or an XHR body. Cancel and the JavaScript deadline
  are checked right before the task starts; a stop after that cancels at once and again on the
  start's acknowledgement (`nativeQueueBarrier`; tripwire test on the native queue), and a recorded
  stop wins over any answer. A small body the OS sent in full before the cancel can still be
  stored: the app never attaches its key (server cleanup: #191). One retry on a network failure,
  with a fresh URL if it expired; `UploadRejectedError` (403/422) and `UploadFailedError` (storage
  refusal, network, or past `EXPO_PUBLIC_UPLOAD_TIMEOUT_MS` plus the file's time at
  `EXPO_PUBLIC_UPLOAD_MIN_BYTES_PER_SECOND`). `MediaPicker`
  renders the list and asks "Camera or library" in `MediaSourceSheet`, a sheet route in the
  caller's stack; `ProgressRing` (kit) draws progress without SVG. Dev demo: `jackfixit://dev/media`
  (signed-in customer). Local uploads need an
  S3-compatible server on the host; docker-compose has none, see the commands below.
- Payments (#59): `src/features/payments`. The accepted quote's card pays through Stripe's
  Payment Sheet (`@stripe/stripe-react-native`, a native module: dev builds only, never Expo Go).
  `POST /v1/requests/{id}/quotes/{quoteId}/payment` returns the sheet's secrets and the
  publishable key (none in the bundle); `usePayQuote` pins every step to the session the tap or
  the accept started in, and `useJobConfirmation` polls `GET /v1/requests/{id}/job` (404 = no job
  yet) while the screen is focused. Card data, the client secret and the ephemeral key never
  reach our code's logs, state or screens. Jest uses the root mock
  `__mocks__/@stripe/stripe-react-native.ts`.
  - **Known limitation, the sheet's language (#771).** Stripe's sheet, including its card errors,
    speaks the phone's language, not the app's. stripe-react-native has no locale option for the
    Payment Sheet (checked up to 0.88.0; Expo SDK 58 pins 0.81.0); only the messaging element takes
    one. So with the app in Spanish on an English phone, the sheet is in English.
  - On iOS the sheet follows the language iOS picks for the app: the iPhone's, or the app's own in
    iOS Settings. Expo's Stripe page asks for `CFBundleAllowMixedLocalizations` and
    `CFBundleLocalizations`. `app.config.ts` sets the first; Spanish is declared only by the
    `es.lproj` that `locales` adds. Not yet seen on an iPhone.
  - No workaround around the SDK. Passing `primaryButtonLabel` would make a half-translated sheet.
    A native per-app language (Android 13+ / iOS) would change the whole app's native locale and
    needs a new build: Cesar's call.
  - Everything the app shows around the sheet speaks the app's language: Pay, the notices, Confirming
    and Paid. `PaymentPanel.test.tsx` checks this.
- Pro jobs (#63 part A): `src/features/pro-jobs`. "Your jobs" on the pro's home lists the active
  jobs soonest first (every page of `GET /v1/pros/me/jobs?active=true`); `/jobs/[id]` (the deep
  link of #65's pushes) is the job, one primary action per step (`jobStep`): On my way and Update
  arrival time (`jobs/[id]/on-the-way`, presets from `EXPO_PUBLIC_JOB_ETA_PRESETS`), I've arrived
  (`jobs/[id]/check-in`: the customer's 4-digit code plus the phone's position, read once at
  submit through `expo-location`, foreground only, after an in-app explanation; refused for good
  opens Settings; no fix within `EXPO_PUBLIC_CHECK_IN_LOCATION_TIMEOUT_SECONDS` offers a retry),
  then Start job. Queries are keyed by and every POST pinned to the session generation; the code
  and the position go into the one request and nowhere else (no state after submit, no cache, no
  log). The tries left after a wrong code come from `ApiError.header()`. A sheet closes once
  (`useSheetExit`), and only for the session it opened in.
- Pro profile (#36): `src/features/pro-profile`, routes under `src/app/(app)/pro` (its layout is
  `ProOnly`: anyone but a pro is sent home). `useMyProProfile` reads `GET /v1/pros/me`, keyed by the
  session generation. "Finish your profile" on the pro's home (`ProfileChecklistCard`, driven by
  `profileChecklist`) and Account > Pro profile open `/pro/profile`: one form whose Save sends a
  single PATCH with only the fields that changed (`profilePatch`; the category and ZIP lists go
  whole, the API replaces the set). The photo is one `profile_photo` upload (`useProfilePhoto`
  over `useMediaUpload`); its key goes with Save, and a failed or refused photo never loses what
  was typed. The limits mirror the API: `BIO_MAX`, `YEARS_MAX`, `EXPO_PUBLIC_PRO_MAX_CATEGORIES`,
  `EXPO_PUBLIC_PRO_MAX_SERVICE_AREAS`.
- Pro documents (#37): `src/features/pro-documents`, routes `/pro/documents` (the list) and
  `/pro/documents/[type]`, opened from Account > Documents. `useMyDocuments` reads
  `GET /v1/pros/me/documents` (keyed by the session generation, asked again on focus: its URLs
  are signed for minutes); `documentRows` gives one row per required type (and any other type
  sent) as Missing, In review, Approved or Rejected with the reason. A type's screen takes one
  photo (`useSinglePhoto`, purpose `pro_document`: photos only), an optional expiry for a license
  or an insurance (MM/DD/YYYY, today or later in UTC as the API reads it) and POSTs it; a pending
  one is replaced by the server. A signed URL is an `Image` source and nothing else: never a log.
- Pro verification (#38): `src/features/pro-verification`. The pro's home lists requests only for
  a pro who is approved and has payouts on (`homeMode`: the API sends requests to no one else);
  until then `ProOnboarding` takes its place: the status
  (`VerificationBanner`, which opens `/pro/verification`), "Finish your profile" and "Send your
  documents" (`DocumentsChecklistCard`), each gone once done, and no opportunity is asked for.
  The profile is asked for again on every return to the home. `VerificationScreen` shows Pending
  (no date promised), Approved ("Finish payout setup", which opens `/pro/payouts`) or Rejected (the
  rejected documents' reasons and "Fix documents"). `ChecklistCard` is in the kit.
- Pro payouts (#277): `src/features/payouts`, route `/pro/payouts`, opened from "Finish payout
  setup" (`PayoutSetupCard`: the home and the verification screen of an approved pro without
  payouts) and from Account > Payouts. `usePayoutsStatus` reads `GET /v1/pros/me/payouts` (Stripe
  is read on every call, so only this screen asks: on open, on focus, on foreground; callers that
  ask together share one request) and asks for the profile again when its `payouts_enabled`
  differs, which is what opens the home. "Set up payouts" / "Continue setup"
  (`usePayoutSetup`) POSTs for a single-use link and hands it straight to `openSetupPage`
  (`expo-web-browser`'s `openAuthSessionAsync`, a native module: the system's browser session,
  never a WebView of ours). The link exists in that one call only: no query, state, screen or log
  holds it (the mutation keeps how the page was left; `gcTime: 0`). The API's return and refresh
  pages send the browser to `jackfixit://payouts?result=return|refresh` (`payouts/links.ts`),
  which ends the session and, through `redirectSystemPath`, opens `/pro/payouts?result=…`: the
  status is asked for again; an expired link says so and waits for the next press (never a second
  link by itself). 429, 409 `payouts_needs_review` (with "Contact support") and 502/503 show calm
  notices, never the raw error.
- Strings: `src/i18n/locales/{en,es}.json` through `useTranslation()`. Signed out, the device
  language picks the catalog (English is the fallback); signed in, the account's saved `locale`
  does (`features/account/AccountLanguage.tsx`), and Settings changes it (`LanguageSection`).
- Config: `app.config.ts` reads `APP_VARIANT` (development, preview, production) to suffix the
  name and bundle id. The Android and iOS ids may differ, and neither can change once published:
  production's Android package is `johngotit.app` (the Play Console app's,
  `ANDROID_PRODUCTION_PACKAGE`), its iOS bundle id `com.jackfixit.app` (App Store Connect's,
  `BASE_APP_ID`, which also gives the Apple merchant id). Development and preview use
  `com.jackfixit.app.dev` and `.preview` on both platforms. Both are set in `app.config.ts`
  (`android.package`, `ios.bundleIdentifier`). The EAS owner and project id are public constants
  there. The API URL is
  `EXPO_PUBLIC_API_URL` (https outside development), set per profile in `eas.json`; the request
  timeout is `EXPO_PUBLIC_API_TIMEOUT_MS`.
- EAS profiles: `development` (dev client, device), `development-simulator` (iOS simulator,
  Android APK; used by the emulator portals), `preview`, `production`.
- User-authored text shown to anyone (review comments first: the public pro profile, #78)
  renders as plain text only: a `Text` child, never markdown, HTML or a WebView, and no
  auto-linked URLs, emails or phones (no `dataDetectorType`, no link parsing). The API's contact
  redaction is not HTML sanitization: `<svg onload=alert(390)>` is stored and returned verbatim
  as a JSON string, so only the rendering keeps it inert (#392).
- UI changes need screenshots from the Android emulator and the iOS simulator, including empty
  and error states.

```sh
# Dev client (not Expo Go): build once on EAS, install the APK, then start Metro for it.
npx eas-cli build --profile development-simulator --platform android   # needs `eas whoami`
adb install <downloaded>.apk                                            # com.jackfixit.app.dev
pnpm --filter @jack/mobile exec expo start --dev-client
pnpm --filter @jack/mobile typecheck
pnpm --filter @jack/mobile lint
pnpm --filter @jack/mobile test        # jest-expo; jest.setup.ts warms RN's lazy components first (#140)
pnpm --filter @jack/mobile exec expo export --platform android --output-dir dist-ci   # bundle check

# Local uploads (#130): an S3-compatible server on the host and a bucket (any S3 client), then
# the API's untracked .env: S3_ENDPOINT_URL=http://10.0.2.2:9000 (the host as the emulator dials
# it; the URL is signed for that host), S3_BUCKET, S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY,
# S3_REGION=us-east-1.
docker run -d -p 9000:9000 -e RUSTFS_ACCESS_KEY=<key> -e RUSTFS_SECRET_KEY=<secret> rustfs/rustfs
```

## Mapbox data boundary

The live map (#353, `src/features/jobs/map`) is the only place where the app talks to Mapbox.

- **Off:** usage and location telemetry. `setTelemetryEnabled(false)` runs right after
  `setAccessToken`, before any map view exists (`LiveMap.tsx`; a test asserts the order). Keep it
  there.
- **Still sent, by design:** the SDK's turnstile event, which counts monthly active users for
  billing (no location; the SDK has no switch for it, and blocking it would break its billing
  contract), and the requests for the style, tiles, glyphs and the Standard style's 3D models.
  Tile ids tell Mapbox which area the map shows.
- **Local only:** the pro's position, the route and the customer's address come from our API and
  live in the map's own sources. The app sends them to no endpoint but our API and logs none of
  them (the PII rule in the root `AGENTS.md`).
- The app makes no directions, geocoding or search call to Mapbox: the route and the street names
  come from our API. Its token is the public `pk.` one (`EXPO_PUBLIC_MAPBOX_ACCESS_TOKEN`).
- Privacy policy (#97): it must name Mapbox as a processor of map requests and billing events.

## Mobile craft bar

Every mobile change ships as if a senior mobile engineer and a senior product designer built it
together. Nothing may look or read like it was vibe-coded. The design reference is
`docs/design/` (brief + slides); the visual language is ADR 0008.

**Design**

- **Platform-native first.** On iOS 26+ the app uses real Liquid Glass for the navigation and
  controls layer: tab bar, top bars, sheets, floating buttons, toasts. Native navigation gestures,
  haptics on meaningful actions (submit, accept, confirm). On Android it feels like Android:
  ripple, predictive back, edge-to-edge. No web-in-a-wrapper patterns.
- **Shape language: bubbles and smooth edges.** Content sits on soft white "bubble" surfaces with
  large continuous-corner radii. Buttons and chips are pills, icon tiles are circles or squircles,
  and callouts are chat bubbles. Hero areas are deep navy with lime-green accents, as in the
  deck. No sharp corners, no hairline-boxed forms, no default-looking controls.
- **Tokens only.** Every color, radius, spacing, type style, shadow and duration comes from the
  theme. A new pattern goes into the component kit (`src/components/ui/`), never inline.
- **Hierarchy and rhythm.** 4-pt spacing grid, generous whitespace, one primary action per
  screen, one headline and one supporting line, aligned edges.
- **Every state designed.** Loading uses skeletons shaped like the final layout. Empty states say
  what to do next. Errors say what happened and offer a retry. Offline and partial-data states are
  covered too. No spinner on a blank screen, no layout jump when data arrives.
- **Motion with purpose.** 150–300 ms, spring-based, interruptible. Respects Reduce Motion and
  Reduce Transparency (glass falls back to solid). No decorative animation.

**Engineering**

- **Feels fast.** Press feedback within 100 ms, 60 fps on a mid-range Android, virtualized lists,
  sized and cached images, optimistic UI where the API allows.
- **Accessible.** Font scale up to 1.3 without clipping, a role and label on every control, WCAG
  AA contrast (also on glass), touch targets ≥ 44 pt (iOS) and ≥ 48 dp (Android). Keyboard and
  safe areas are handled on every form: no field hidden by the keyboard, no content under the
  notch or home indicator.
- **Senior code.** Small typed components, logic in hooks, no `any`, no dead or copy-pasted code,
  no magic numbers, no TODO without an issue, names from `docs/glossary.md`.

**Proof in every PR**

- Each changed screen is compared side by side with the design reference on the Android
  emulator. Every visible difference you can name is fixed: alignment, spacing, radius, weight,
  color.
- The PR shows the screenshots next to the reference and lists what the human must check on the
  iPhone (Liquid Glass renders only on iOS 26: a real iPhone or the Xcode 26 simulator; neither is
  available on this Windows machine, so the iPhone check is the human's).

The deck is a **look** reference only. Its copy and features never override the product rules.
That means no "guarantee", "insured", "upfront pricing" or escrow claims (legal copy rule), only
the 5 MVP categories, and only features that work today.
