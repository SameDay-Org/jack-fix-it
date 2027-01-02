# apps/api

FastAPI + SQLAlchemy 2 async + Alembic + ARQ, Python 3.12, managed with uv. Root `AGENTS.md`
rules apply.

## Layout and layering (ADR 0003)

- Domain code lives in `app/modules/<domain>/`: `router.py` (HTTP only), `service.py` (business
  rules, transactions), `repository.py` (SQLAlchemy queries), `models.py` (ORM), `schemas.py`
  (Pydantic in/out). A module calls another module's service, never its repository.
- Vendor SDKs (Stripe, Twilio, Resend, Expo Push, S3, Google, Mapbox) are wrapped in
  `app/integrations/`; services call the wrapper, and tests replace it there.
- Public routes go under `/v1`: include the domain router in `app/api.py`.
- `app/config.py` `Settings` is the only reader of env vars (env name = field name in upper
  case). Add new names to `.env.example`; secrets stay commented, with their task ID.
- Access (`app/modules/auth/permissions.py`): every new `/v1` route picks exactly one of public
  (added to `PUBLIC_ROUTES` with a reason), `CurrentUser`, `AppUser` (customer, pro),
  `PanelUser` (agent, admin), `CustomerUser`, `ProUser`, `AdminUser` or `require_roles(...)`. A
  wrong role is 403. A `/v1/admin` route an agent may call asks for a permission instead, or
  is listed as open to any staff member with its reason (#724, `staff/permissions.py`,
  "Permissions on the routes" below). Resources addressed by id call `ensure_owner` (404 for
  anyone else) or a feature rule, and carry a test proving user A cannot read or change user
  B's.
  `tests/test_route_permissions.py` fails CI on a route with no decision. Never
  `AuthenticatedUser` on a new route: it lets in an account that must change its password
  (#856, below), and `tests/test_password_change_gate.py` fails on it.
- Sessions (#161): an access token names its refresh family (`sid`). Every authenticated
  request reads the account (status and role) and whether that family is still live, never
  cached, so logout, reuse detection, a password reset, a suspension or a demotion take effect
  at the next request. Database reads only, no Redis: with the database down a request fails,
  it never passes. A token without `sid` was issued before #161 and works until it expires.
- Errors: raise an `AppError` subclass from `app/errors.py`; responses always have the shape
  `{"error": {"code", "message"}}`. Unexpected exceptions become a generic 500.
- Logging: `logging.getLogger(__name__)`, an event-style message plus `extra={...}`; the JSON
  formatter adds the request id. Ids only, no PII.

## Database

- Models subclass `app.db.Base` (naming convention set) and `app.db.IdTimestampsMixin`;
  `app.db.import_models()` (used by `alembic/env.py`) imports every `app/modules/*/models.py`.
  Table conventions (UUID keys, enums, cents, foreign keys) are in ADR 0007.
- `uv run alembic revision --autogenerate -m "<what>"`, then read and fix the generated file.
  Money columns are integer `*_cents`. Prove `upgrade` → `downgrade` → `upgrade` locally.
- Migrations run on Railway as the api service's pre-deploy command.
- **Status guard (#163).** Request and job statuses change only through `RequestStateMachine`
  and `JobStateMachine`, and the database enforces it.
  - **The trigger:** triggers on `service_requests` and `jobs` refuse any status change, and any
    insert with a status other than the column default. The refusal is SQLSTATE 42501, with a
    message naming the table only.
  - **The exception:** a write passes only while the transaction-local setting
    `app.status_writer` names that very row, `<table>:<row id>`. A machine first flushes
    everything pending (the drain: an unrelated status write fails there, unauthorized), checks
    that nothing but its locked row is pending, then sets the token around its single flush and
    clears it in a `finally`. It is `set_config(..., true)`, so it never outlives the
    transaction on a pooled connection, and no other row or table can ride along.
  - **Who may set the token:** nothing else in `app/` or `scripts/` may, and a static test fails
    if anything does.
  - **Tests** create rows in a given status with `tests/helpers.py::as_status_writer`, whose
    wildcard token `fixtures` the trigger accepts only in a database whose own setting
    `app.status_writer_fixtures` is `on`. `tests/conftest.py` sets it on the test database; no
    production database has it.
  - **What it protects against:** accidents, meaning app code, scripts and raw SQL that write a
    status without going through a machine. It is not a security boundary. Any connection, of
    any role, can set both settings for its own session (`set_config`), so a client that wants
    to forge the token can. The static test is what keeps app code from naming them.
  - **A refusal is a bug:** it reaches the API as a 500 and is never mapped to a 4xx. The logs
    get `status_guard_refused` with the table name and a sanitized `unhandled_error`. Like every
    database error, it is logged as a summary only (`app/db_errors.py`): never the statement,
    the parameters or the driver's message, which can hold SQL literals.
  - **SQLAdmin (#41) cannot change a status by design.** A status change is a state-machine
    action with its own endpoint.
- **audit_log (#58).** Every staff action on money writes one row through `AuditService.record`
  (`app/modules/audit`): today the two recovery scripts (`scripts/resolve_payment_intent.py`,
  `scripts/resolve_payout_account.py`), which take a required `--operator` (an active admin's
  email, resolved before anything else; anyone else is refused and nothing changes) and an
  optional `--reason`. The row names the actor's user id, the action, the entity and its
  before/after, and is flushed in the same transaction as the change, so a failed audit write
  rolls the change back; `record` checks again that the operator is still an active admin; a
  refusal or a dry run writes nothing. Append-only: a trigger refuses UPDATE, DELETE and
  TRUNCATE (SQLSTATE 42501). before/after hold ids, statuses, Stripe object ids and
  timestamps only, never PII or secrets; a new staff money action adds an `AuditAction`.
  A staff action the BDC takes too goes through `AuditService.record_staff_action`, which
  takes an active agent or admin: today a support ticket's status (#274,
  `PATCH /v1/admin/support/tickets/{id}`), the review of a pro (#41: a document's review and
  the profile's approval or rejection under `/v1/admin/pros`, with the reason, masked) and
  a pro's fee override (#716, the one money action the BDC takes: its service checks the
  role's range before it writes), written in the change's transaction the same way. The staff read of a pro for
  review (`GET /v1/admin/pros/{id}`: the legal name and the documents' URLs) writes its row
  through `record_read` and commits it before answering. A row names its actor, always, with one
  exception: a `SYSTEM_ACTIONS` action (today a person's email answer stored on a ticket, #878),
  written by `record_system_event` with a NULL actor, which the table's CHECK allows for those
  actions alone. A new one needs a migration of that CHECK. Admins read
  the log itself through `app/modules/activity` (#727, below); those reads write no row. A new
  `AuditAction` also goes in `activity/kinds.py`.

## Operations queue (#81)

`/v1/admin/requests` (`app/modules/ops`, `RequestsStaff`: `manage_requests`, #724;
`NoStoreRoute`) is the BDC's queue.

- **Buckets.** A request is in one bucket, computed in SQL by
  `requests/queue_repository.py::bucket_of`, in this precedence: `problems`, `urgent`, `new`,
  `waiting_customer`, `waiting_pro`, `quote_ready`, `scheduled_today`, else `other`. What it
  needs from other modules (the job, its start, the pending quotes, the open tickets, the ZIP)
  comes in as their subqueries (`QueueSources`): add a bucket there, never a join on another
  module's table. The thresholds are settings: `OPS_FIRST_CONTACT_SLA_MINUTES`,
  `OPS_QUOTE_WAITING_MINUTES`, `BUSINESS_TIME_ZONE` ("today" is read by Postgres in that zone).
- **Contacts.** The list and the summary carry no phone, email, last name or street. Only the
  card (`GET /v1/admin/requests/{id}`) does, and each card read writes its `audit_log` row
  (`record_read`) and commits it before answering. Media are the privacy-safe copies only.
- **Claim / release** change `assigned_agent_id` only, under the request's row lock, each with
  its `audit_log` row (`record_staff_action`). They never set `first_contact_at` and never
  touch the status (`RequestStateMachine`).
- **Unattended (#909).** A request stays its holder's when an admin turns their
  `manage_requests` off or deactivates them, and then nobody works it. The open ones
  (`CLAIMED_OPEN_STATUSES`) held by someone outside `AgentPermissions.attending_ids` are on the
  admins' home (`requests_unattended`), and `POST /v1/admin/requests/release-unattended`
  (`AdminUser`) lets go of them, each audited as a release, at most `UNATTENDED_BATCH` a call. It
  takes the rows in one statement with SKIP LOCKED: it never waits for a request, so it cannot
  deadlock with an account deletion, which locks several.
- **Hold (#82).** Asking the customer for more information parks the request in `reviewing`
  with `info_requested_at` set; the re-dispatch (#478, the sweep and the kick) leaves a held
  request alone, and `DispatchService.dispatch` reads the hold under the request's row lock,
  so a run queued before the hold (the first dispatch, the sweep, a kick) ends as `held`
  (#511). Resume, a status change and a manual assignment release it. Whatever else moves a
  held request on releases the hold in the same transaction.
- **Status by hand (#82).** Only along the state machine's staff edges, never into
  `finding_pro` (dispatch owns it: the offer and the move go together) and nothing out of
  `accepted` (the payment and its cancellation own it). `ops/actions.py::status_changes` is the
  one list; the card's `allowed_status_changes` reads it.
- **Manual assignment (#82).** `DispatchService.assign` is the only way to offer a request to a
  pro staff chose: it asks what the automatic dispatch asks (approved, payouts enabled, the
  category, an active area with the ZIP, an active pro account), answers one refusal per
  reason (each its own 409 in `ops/errors.py`), and never sends a request to a pro twice. No
  other module inserts a `request_dispatches` row. The eligible list (`eligible-pros`) names
  pros by first name and last initial only.
- **Web requests and guests (#86).** A request made on the web without an account belongs to a
  guest customer: `users.status = guest`, no name or phone, an `@guest.invalid` email, a
  hash nothing verifies; the sign-in refuses it by status too. Its contact (first name,
  email, phone, consent) lives only in `web_request_contacts`, which only the BDC card reads
  (`customer.has_account` false). A guest's request is never dispatched in the MVP: the
  automatic dispatch returns `no_account`, the sweep leaves it out (`UserService.guest_ids`),
  and a manual assignment refuses with 409 `request_without_account`. Code that lists,
  counts, notifies or charges customers must leave guests out.
- **Offers read the pro under locks (#511).** The request's row lock does not cover a pro's
  eligibility, so every offer (by hand or automatic) reads the pro again in the writing
  transaction, FOR SHARE until the commit, in this order: the request (FOR UPDATE), the ZIP's
  active service areas, the pro's account, its profile, its category and area rows. The
  account goes first because the one writer of both takes them in that order (a pro's new ID
  photo: PATCH /v1/auth/me locks the account, then writes the profile's photo, #250); every
  other profile writer locks the profile FOR UPDATE first and writes no account, and the
  account writers write the account alone (#511 round 2: the other order deadlocked). A
  revocation committed before that read refuses the pro; one after waits for the offer's
  commit. A new writer of these rows keeps that order; `tests/test_dispatch_locks.py` runs
  the real photo write against both offers.

## Home board (#777)

`GET /v1/admin/home` (`app/modules/adminhome`, any active staff member, `NoStoreRoute`) is the
panel's home: each card is one statement in the module that owns its table (`app/board.py`),
read through that module's service, and the board stays within 12 statements, however many rows
(a test counts them; every request's token takes two more, the account and its session). A new
card is a `Board` read in its module plus a source in `AdminHomeService`, never a join from
`adminhome`, and its line in `CARD_PERMISSIONS` (#724): the permissions of the
route its rows open, or none; one that is an admin's work is in `ADMIN_CARDS` too (#909). A
card an agent cannot open is neither listed nor read;
`me.claimed_open` and `me.followups_due` are null without `manage_requests`, and
`me.resolved_today`, what they closed themselves, stays. Every staff member reads the board, so
it holds counts and never an amount of money (#909). Rows carry safe facts (`label`), never
a sentence, a contact or text someone typed; a source that fails answers `available: false`
alone; the urgent targets are the `HOME_*` settings (1 to 30 days each: outside that the API
does not start).

## Live support chat (#732)

A pro talks live with the BDC from the app (`app/modules/support_chat`; a module of its own,
not `support`, whose tickets are another aggregate). Today the module holds the tables, their
part of the account deletion, the pro's list and create (#733), the pro's thread, send and
read position (#734), the panel's inbox, counts, thread and read position (#735), the team's
actions (#736), and the BDC's email and the pro's push (#737).

- **Tables.** `support_chats` (one conversation, named by its `subject`),
  `support_chat_messages` (append-only; `from_staff` tells the team's messages from the pro's)
  and `support_chat_reads` (one read marker per user and chat, moved forward only). No foreign
  key cascades. One is named by hand, `fk_support_chat_reads_last_read_message_id_messages`:
  the convention's name is one character longer than Postgres keeps.
- **Statuses.** `requested` (the pro waits; nobody writes), `open` (an agent accepted it with
  the first message and is assigned) and `closed` (read-only for good). CHECKs tie the status
  to `assigned_agent_id`, `accepted_at`, `last_message_at`, `closed_at` and `closed_by_id`, so
  write a status and its columns in one UPDATE. The history stays forever: no purge.
- **One active chat per pro.** The partial unique index `uq_support_chats_pro_user_id_active`
  (`ACTIVE_CHAT_INDEX`, over `requested` and `open`) refuses a second one. A create catches the
  violation by name (`app.db.violated_constraint`), so two creates racing give one chat.
- **Order.** The service takes a message's `created_at` from the database clock under the
  chat's row lock (FOR NO KEY UPDATE) and writes `support_chats.last_message_at` in the same
  transaction, so a chat's messages commit in `(created_at, id)` order. The `after` cursor and
  the read markers rely on it.
- **PII.** A subject and a body are stored as typed and never redacted: only the pro and the
  team read them. They are never logged; logs and the audit log carry ids and counts.
- **Whose chat.** `support_chats.pro_user_id` alone says whose a chat is: every statement of the
  pro's routes names the caller there, and the team reaches a chat by `support_chat` (#724). A
  `support_chat_reads` or `support_chat_messages` row never proves access (the tables accept
  any user as a reader or a sender).
- **The pro's routes (#733).** `GET /v1/support/chats` and `POST /v1/support/chats`, `ProUser`
  only (customers, agents and admins get 403), `NoStoreRoute`. The list is the caller's chats,
  newest first with a cursor, each with `unread_count` (the team's messages, `from_staff`, after
  the caller's own marker) and the page with `unread_total` over all of their chats: two
  statements whatever the number of chats. A create takes a `subject` (trimmed, 1 to 80
  characters counted as typed, at least one visible; no format character (Cf) but the zero
  width joiner and non-joiner, so no bidi control, zero-width space or tag: #811,
  `SUBJECT_FORMAT_ALLOWED`) and answers 409 `support_chat_active` while one is requested or
  open; it is limited to `SUPPORT_CHAT_CREATE_LIMIT` per `SUPPORT_CHAT_CREATE_WINDOW_SECONDS`
  per pro. The count is every attempt whose body was parsed, a refused one included (a
  subject's 422, the 409); a body the JSON parser refuses (a 422 before the route runs) spends
  no slot.
- **A create and the account deletion.** The create reads the pro's account under a share lock
  (`UserService.get_current_shared`) before the insert and refuses one no longer an active pro.
  The deletion takes the same row first (FOR UPDATE), so a chat either commits before the
  erasure runs, which erases and closes it, or is never written. Keep that order (the account,
  then the chat) in every writer of a chat.
- **The pro's thread (#734).** `GET /v1/support/chats/{id}/messages` answers the chat (as in
  the list) and its messages newest first, each `me` or `team` (never who on the team), with
  `next_cursor` (older), `newest_cursor` and `more_after` (the poll: `after` returns only what
  was stored strictly after a position, the oldest page-size first, as the job chat's #73
  part 2), and `unread_count`. `after` with `cursor` (an empty one too), an empty `after` or a
  tampered value is a 422. It never writes; a requested chat answers its status and no items.
  Another pro's chat is the same 404 as an unknown id: one statement finds the chat by id and
  owner (`SupportChatRepository.get_of_pro`).
- **A send (#734).** `POST /v1/support/chats/{id}/messages {body}` (trimmed, 1 to 2000
  characters) only while the chat is open: 409 `support_chat_not_accepted` while requested,
  409 `support_chat_closed` once closed. Lock order: the pro's users row FOR KEY SHARE
  (`UserService.get_current_key_shared`), then the chat FOR NO KEY UPDATE, the account
  deletion's order (the user FOR UPDATE, then the chats in its erasure); a send that waited
  for a deletion reads a deleted account and answers 403. The team's writes (piece 5) take the
  chat's row the same way, so a close and a send run one after the other. Limited to
  `SUPPORT_CHAT_MESSAGE_RATE_LIMIT` per `SUPPORT_CHAT_MESSAGE_RATE_WINDOW_SECONDS` per user per
  chat, counted as the create's limit is (a parsed attempt counts, refused or not; a body the
  JSON parser refuses does not).
- **The read position (#734).** `POST /v1/support/chats/{id}/read {up_to}` moves the caller's
  own marker forward only (one upsert), in every status; a message of another chat is a 422
  `invalid_message`. Logs carry ids and a body's length, never a body or a cursor.
- **Account deletion** (`support_chat/erasure.py`, run by `accounts.eraser` for every role).
  The rows stay. The subject of each of the pro's chats and the body of every message in them,
  the team's too, become `ERASED_TEXT` (privacy-v3 7.2: an answer repeats the pro's name or
  phone), and so does anything the account sent as a pro elsewhere. A chat still
  `requested` or `open` is closed with `closed_by_id` NULL. It runs three statements in that
  order (subjects, bodies, the close): the first locks the pro's chats until the commit, so a
  send that holds a chat's lock is erased by the second, and one that waits finds the chat
  closed. It is idempotent, and the worker's second pass erases a chat or a message that landed
  after the commit.
- **The team's inbox (#735)** (`support_chat/inbox.py`, `staff_router` under
  `/v1/admin/support/chats`, `SupportStaff`: pros, customers and the agents without
  `support_chat` get 403, before any chat is looked up, #724; `NoStoreRoute`). The others
  read every chat, in every status. `GET ?group=requested|open|closed` lists one group in its
  index's order (`repository.INBOX_ORDER`): requested oldest first by `(created_at, id)`, open by
  `(last_message_at, id)` and closed by `(closed_at, id)`, newest first. Its cursor names the
  group (`cursors.py`), so another group's cursor is a 422. An item names the pro, the
  assignee and the closer by first name alone (`UserService.first_names`, one statement for the
  page; `pro_deleted` for a deleted pro; `closed_by_id` null when the account deletion closed
  it) and carries the caller's `unread_count`. Three statements a page, whatever its size.
- **Unread, per staff member (#735).** The pro's messages (`from_staff` false) after the
  caller's own marker, all of them without one: another staff member's reading changes nothing
  in the caller's counts, and a staff message is never news. `GET .../summary` answers
  `requested` (every chat waiting) and `unread_chats` (the caller's own open chats, assigned to
  them, with news) in one statement: the panel's badge and tab title. An admin's
  `unread_chats` also counts the open chats whose assignee cannot attend them (#736,
  `AgentPermissions.attending_ids`): no longer an active agent or admin, an agent without
  `support_chat` (#724), or an invitee who never accepted the invite. A deactivated agent
  (#722), and one whose
  permission is turned off, keep their chats, and only an admin hands them over, so the pro's
  next message reaches every admin's badge, not nobody's.
- **The team's thread and read position (#735).** `GET .../{id}/messages` pages and polls as
  the pro's thread (`cursor`, `after`, `newest_cursor`, `more_after`); each message is `pro` or
  `staff`, a staff one with its writer's first name. `POST .../{id}/read {up_to}` moves the
  caller's own marker, forward only, in every status. An unknown chat is a 404. Nothing here
  writes a chat or a message, so nothing takes a chat's row lock; reads are not audited, and
  logs carry ids only.
- **The team's actions (#736)** (`support_chat/actions.py`, on `staff_router`, `NoStoreRoute`).
  `POST .../{id}/accept {body}`: anyone of the inbox's team; the first message is required (422
  without); a requested chat becomes open, assigned to the caller, with `accepted_at`, the
  message and `last_message_at` at one clock read; an open one is 409
  `support_chat_already_accepted` (the first accept wins), a closed one 409
  `support_chat_closed`. `POST .../{id}/messages {body}`: the assignee only (anyone else, an
  admin too, 403 `support_chat_not_assignee`), while open; limited to
  `SUPPORT_CHAT_STAFF_MESSAGE_RATE_LIMIT` per `SUPPORT_CHAT_STAFF_MESSAGE_RATE_WINDOW_SECONDS` per
  staff member per chat, counted as the pro's limit is. `POST .../{id}/close`: the assignee or
  an admin, while open (requested: 409 `support_chat_not_accepted`, so the pro always gets an
  answer); records `closed_by_id` and `closed_at`; a closed chat answers as it is and nothing
  is written. `PATCH .../{id}/assignee {agent_id}`: admins only, while open, to an active agent
  or admin (422 `invalid_assignee`) who may attend it (an agent without `support_chat`: 422
  `assignee_lacks_permission`, #909); to the current assignee nothing is written. An invitee who
  never accepted the invite is not a team member yet (#722): never an assignee, so the
  hand-over to them and their own accept are 422 `invalid_assignee`, the same rule as the
  badge's.
- **Who acts, and the lock order (#736).** The caller's role, status and permission are read as
  last committed, their row share-locked first (`AgentPermissions.current_holder`); then a
  new assignee's row (FOR SHARE); then the pro's FOR KEY SHARE; then the chat FOR NO KEY UPDATE
  (`SupportChatRepository.get(lock=True)`), and the clock is read under it. A status is written
  with its columns in one UPDATE (`SupportChatRepository.accept`, `close`). A deactivation locks the
  agent's row only, and the account deletion the pro's then the chats, so none of them meets a
  chat lock taken before a users row. Each action writes its audit row
  (`support_chat.accept|message_sent|close|reassign`, entity `support_chat`: ids and statuses,
  never a subject or a body) in its own transaction, so an audit failure leaves nothing of it.
  Logs carry ids and a body's length. All of it asks for `support_chat` (#724), but the
  hand-over, which is for admins.
- **What it announces (#737)** (`support_chat/notify.py`), each after the commit and never failing
  the request. A create emails the BDC once: `BDC_ALERT_EMAIL` in `BDC_ALERT_LOCALE`, fixed words
  (`support_chat/email_copy.py`, never the subject), Resend key `support-chat-requested:<chat id>`;
  no address is an info log, a failed send an error log with the chat id. Every team message, the
  accept's first included, pushes the pro (`support_chat_message`, MESSAGES group,
  `/support/chats/<id>`) unless they have the chat open or are in the cooldown: the job chat's
  `RedisChatPresence` on the `support_chat` prefix, keyed by chat and pro, marked by the pro's
  thread read and read marker. The services take a `SupportChatNotifier`; tests build them with
  `quiet_support_chat_notifier()`, and `make_app` (and `test_chat_originals._app`) install an
  in-memory presence (`get_support_chat_presence`) and the quiet queue.

## Live position (#350)

The pro's position while on the way (`jobs/location.py`) lives in Redis only: the latest one per
job, for `PRO_LOCATION_TTL_SECONDS`, never in Postgres, never in a log or an error body (ids and
the event name only).

- **Tracking** is the time from On my way to the check-in. Outside it a ping is 409
  `not_on_the_way` and the customer reads `{"position": null}`.
- **Delete on leave.** `JobStateMachine.transition` (any move out of `on_the_way`) and
  `JobExecutionService.check_in` delete the position under the job's row lock, before the
  commit; a ping holds the row `FOR SHARE` until its Redis write, so none lands after the delete.
- **Build with the store.** Whatever can move a job out of `on_the_way`, or check a pro in, passes
  a `JobLocationStore` to the machine or the service. Without one that step raises
  (`RuntimeError`, nothing written) instead of leaving a position behind. Tests use
  `tests/conftest.py::InMemoryJobLocationStore` (`make_app` installs it).
- **Its own Redis.** Positions go to `LOCATION_REDIS_URL`, a Redis that keeps nothing but its
  live keys (no RDB, no AOF, slow log off); `jobs/location_guard.py` asks it (`CONFIG GET`)
  and remembers the answer for `LOCATION_REDIS_RECHECK_SECONDS`. In staging and
  production a Redis that is missing, keeps positions or will not say makes both routes
  answer 503 `location_unavailable`; a delete is never refused. Development and test fall
  back to `REDIS_URL`'s and only log. Never point a test at `CONFIG SET` on the shared Redis:
  `tests/test_pro_location_retention.py` has a stand-in. Deploy contract: `docs/railway.md`.
- **No HTTP cache.** `location_router` uses `NoStoreRoute` (`app/middleware.py`): every
  response of these routes, errors included, says `Cache-Control: no-store`. Use the same
  route class for any new route that returns a position.

## Route to the address (#351)

`GET /v1/jobs/{job_id}/route` (`jobs/route.py`) answers the pro's driving route to the job's
address while the job is tracked, computed by Mapbox (`app/integrations/mapbox.py`; tests
replace `get_route_provider`). No position yet, an address Mapbox cannot place and no road
there are all `{"route": null}`; Mapbox failing or without `MAPBOX_ACCESS_TOKEN` is 503
`route_unavailable`.

- **It follows the position's rules.** A route starts at the pro's position and ends at the
  customer's address. The computed route is cached in the positions' Redis only
  (`get_job_route_cache`), written only while the job's position is there and for no longer
  than that position has left (at most `ROUTE_CACHE_SECONDS`), and deleted with it
  (`RedisJobLocationStore.delete`). Never Postgres, never `REDIS_URL`'s Redis in staging or
  production. `route_router` is a `NoStoreRoute`.
- **Mapbox is asked sparingly.** The cached route is answered until the pro is more than
  `ROUTE_REFRESH_DISTANCE_M` from where it starts, and one request at a time asks for a job
  (`JobRouteCache.claim`). That request reads the cache again once the turn is its own, inside
  the `try` whose `finally` ends the turn: a request that had the turn since its first look may
  have kept the route already. The turn lasts `turn_seconds`: Redis counts from the moment it
  takes the claim, so it covers the claim's answer, the second read, both Mapbox calls, the
  write and the end of the turn, each at its deadline; a step added to a turn is counted
  there. The claim holds its request's token and is ended by compare-and-delete, so a request
  that outlived its turn never ends the next one's. After a failure Mapbox is not asked again
  for that job for `ROUTE_RETRY_SECONDS`; polls meanwhile get the 503 without a call.
  Directions is a POST: positions travel in the body, not the URL.
- **Geocoding: once, when the switch is on (#384).** With `GEOCODE_ON_SAVE` the worker task
  `geocode_address` (`addresses/geocode.py`), queued after POST /v1/requests commits, places
  the request's address once with Mapbox's permanent geocoding (`permanent=true`, the only
  kind that may be stored) and keeps the point in `addresses.lat/lng`, only when Mapbox puts
  it in the address's own state and ZIP. The route reads that point and makes no geocoding
  call. A row without a point (made with the switch off, or a geocode that kept nothing) is
  placed by the route itself with temporary geocoding, each time: that answer is used and dropped,
  since Mapbox's terms forbid caching or storing it. A request's address is never edited; if
  that changes, the edit clears the point in the same write
  (`tests/test_address_geocode_guard.py` fails until it is looked at). The point is for the
  server's own use: no response carries it, and no log either.
- **Logs.** The job's id and the event name only: no coordinate, address, street name, token,
  URL or text of Mapbox's. Sentry's breadcrumb of a call to Mapbox says `[mapbox]` where its
  URL would be (`app/observability.py`).

## Worker

ARQ tasks are async functions registered in `app/worker.py` `WorkerSettings.functions`. Make
them idempotent: they can run twice.

- **Media copies (#173).** `sanitize_request_media` makes a privacy-safe copy of each request
  photo and video (no EXIF, GPS, XMP or video tags) under an opaque `m/<32 hex><ext>` key.
  A video's copy also drops every SEI unit from its bitstream (a drone's or dashcam's GPS,
  #182), and one whose HEVC decoder configuration still holds user data fails; a codec
  without a SEI filter in `sanitize.py` is never copied, whatever `MEDIA_VIDEO_CODECS` says.
  Only a `ready` copy may ever be shown to a pro; a `failed` one never is. Videos need the
  ffmpeg binary: the Docker image installs it, and so does CI. Locally the video tests skip
  without it. ARQ ends a job at its timeout for good (no retry), so every step of the job is
  bounded and each try stops itself `MEDIA_SANITIZE_SETTLE_SECONDS` before it
  (`media_copies.py`); `tests/test_media_copy_deadlines.py` runs the real worker on Redis.
- **Re-dispatch (#478).** A request sent while no pro was eligible keeps no
  `request_dispatches` row. The cron `redispatch_stalled_requests` (`dispatch/tasks.py`, every
  `REDISPATCH_SWEEP_MINUTES`) queues `dispatch_request` again for up to
  `REDISPATCH_BATCH_SIZE` such requests (received or reviewing, a category, no row at all,
  created within `REDISPATCH_MAX_AGE_DAYS`), oldest first (`dispatch/stalled.py`). It never
  dispatches inline: the job id `dispatch:<request id>` dedupes, and dispatch locks the request
  and checks everything again. When a pro may have become eligible (approved, payouts enabled,
  categories or areas changed), that module queues one `redispatch_for_pro` after its commit
  (`dispatch/kicks.py`, job id `redispatch-pro:<pro id>`); a kick that cannot be queued is
  logged and never fails the change. A request with any row stays with the existing flow.
- **Account deletion (#97).** `POST /v1/me/delete` (accounts) anonymises the caller's account
  in place, in one transaction, confirmed with the current password and rate-limited per user;
  staff are refused (their accounts are made by script). The users row stays (jobs, payments,
  reviews and the audit log point at it): status `deleted`, email `deleted-<hex>@deleted.invalid`
  (the real one is free for a new account), no password, phone, names, home or photo, a new card
  code, every session revoked. Refused with a 409 per reason while something is in flight
  (accounts.errors), a tip included (`tips.erasure`: being paid, or still owed to the pro);
  a customer's open requests are cancelled instead. Every module erases its own part in its
  `erasure.py`, over its own tables (`accounts.eraser` runs them). A new table that holds a
  person's data gets its part there, or is named as kept, and `plant_everything` in
  `tests/test_account_deletion.py` plants a row of it: the sweep there finds only the values the
  test planted, so a table no test plants is not checked. A `launch_interest` row with the
  account's email goes too (`interest/erasure.py`, #590). Locks: the customer's cancellable
  requests, then the user's row FOR UPDATE (a payment's order); the checks read each stage
  before the next. A request the account sent before the deletion may still write after its
  commit: the worker erases the account again after `ACCOUNT_DELETION_SETTLE_SECONDS`. Kept
  untouched: jobs, payments, transfers, refunds, cancellations, disputes, reviews, quotes, the pros'
  fee tiers (`pro_fee_tiers`: numbers and dates only, #611) and the audit log. What staff type on a
  dispute, a refund or an audit row outlives the account, so its contacts are masked before it is
  stored (#984); the rows written before are not rewritten, and every read masks them. The shared
  name readers (`UserService.public_names`, `first_names`, `legal_name`) show "Deleted user", and a
  deleted pro is never hireable. The files' rows go at once; the worker deletes the files from
  storage (those rows named, and every other upload under `u/<user id>/` but the job and dispute
  photos; the last pass comes after the upload URLs' lifetime, any media copy and the second
  erasure) and detaches the cards in Stripe (`accounts.cleanup`: a task after the commit and the
  `retry_account_cleanups` sweep, through the `account_deletions` row), never through the orphan
  sweep. A request address keeps its city, state and ZIP and loses its street and point
  (`AddressRepository.erase_for_user`, the one other write `tests/test_address_geocode_guard.py`
  allows). Ids and counts only in the audit row and the logs.
- **Terms (#97, #674).** `TERMS_VERSION_IN_FORCE`, `PRIVACY_VERSION_IN_FORCE` and
  `PRO_AGREEMENT_VERSION_IN_FORCE` (`app/config.py`, the versions the website publishes) name the
  legal texts in force (the apps hold the texts); a new version is a change to them in code, with
  the web document, and the env variables of the same names only override them. Customers
  accept terms and privacy, pros also the pro agreement (`terms.types.KINDS_BY_ROLE`).
  `GET /v1/me/terms`, `POST /v1/me/terms-acceptance` (idempotent per user, kind and version) and
  `UserOut.terms_required`, which every `UserOut` carries (register, login, refresh, `/me`).
- **Staff accounts (#721).** An admin invites a BDC agent (`app/modules/staff/`): `POST
/v1/admin/agents` (`AdminUser`) makes the account with a password nobody knows (a throwaway
  Argon2 hash, so a login costs the same) and one `staff_invites` row, audited by `record`
  (`staff.invite`), then emails `<PANEL_INVITE_URL>#token=<token>`. The token is
  `secrets.token_urlsafe(32)`, in the fragment so no log or Referer holds it; only its SHA-256
  hex is stored (as a refresh token) and the raw value exists only in the email. `POST
/v1/staff-invites/accept` (public, `PUBLIC_ROUTES`, `limit_per_caller_ip`) spends it: one 400
  `invalid_invite` for every bad token, the password length checked first, every session
  revoked, audited by the agent (`record_staff_action`). `POST /v1/admin/agents/{id}/invite`
  replaces the open invite (the old link dies; at most `STAFF_INVITE_DAILY_LIMIT` per agent per
  24 h, counted in the database) and `GET /v1/admin/agents` lists the team. Lock order for every
  writer of an invite: the agent's users row (`get_for_update`), then its invite rows. The invite
  email is the one email with a link (`email_layout.Link`); Resend click tracking must stay off.
  Admins are still made only by `scripts/create_staff_user.py`.
- **Staff deactivation (#722).** `POST /v1/admin/agents/{id}/deactivate` and `/reactivate`
  (`AdminUser`, `{reason}` optional, up to 500 characters, kept in `audit_log.reason`
  only): the target must be an agent (an admin, a customer or an unknown id is 404). One
  transaction: the admin is checked active, the agent's users row is locked FOR NO KEY UPDATE
  (`UserService.get_for_status_change`, not `get_for_update`: a token refresh in flight holds
  its family's lock and inserts a row that references the user, so under FOR UPDATE it
  deadlocks with the revocation), then for a deactivation the status goes active to suspended,
  every session is revoked
  (`revoke_all_sessions`: the access token fails at the next request, the refresh token at
  once, a login is 403 `account_suspended`) and the open invite is revoked (the link is a 400
  `invalid_invite`), audited `staff.deactivate`; already suspended is 409
  `agent_already_inactive`. A reactivation sets suspended to active with a new temporary password
  (`temporary_password`, required, #885: see "Temporary passwords"), restores no session, audited
  `staff.reactivate`; already active is 409 `agent_already_active`. The answer is the agent's
  `TeamMemberOut`. An invited agent who never accepted (`StaffInviteRepository.never_accepted`:
  has an invite row and none accepted) is not a team member yet: the password reset serves them
  as an unknown email (`forgot` sends nothing and stores no code; a code that exists is refused
  at the reset), and `GET /v1/admin/staff` (the assignee pickers) leaves them out; a
  follow-up's `assigned_to` is refused for them too (409 `assignee_invite_not_accepted`, nothing
  written). An agent who never accepted and was reactivated before #885 gets a new link from the
  invite re-send, which accepts a revoked latest invite for that reason.
- **Agent permissions (#723).** Seven permissions (`staff/types.py::Permission`): `approve_pros`,
  `review_documents`, `resolve_disputes`, `financial_actions`, `edit_pro_fee`,
  `manage_requests`, `support_chat`. Table `staff_permissions`: a row IS a grant (unique
  user+permission, `granted_by` null for a default), taking one away deletes the row; the audit
  log keeps the history. An admin has all seven and needs no row. A new agent gets
  `DEFAULT_AGENT_PERMISSIONS` (everything but `financial_actions` and `resolve_disputes`) in the
  same transaction as the account: the invite (`POST /v1/admin/agents`), `scripts/create_staff_user.py`
  (a new agent, or a customer or pro promoted to agent, through `AgentPermissions.grant_defaults`),
  and the migration, which backfilled every agent that existed (any status; it keeps its own
  copy of both lists, and a test pins them to the code's). Always read from the database,
  never cached or put in the token. Other modules read them through `AgentPermissions` alone:
  `of(account)`; `current_holder(user_id, *any_of)` for the caller of a write;
  `attending_ids(permission)` inside a query, for who can do the work it opens (the admins, the
  agents who hold it, never an invitee). `PUT /v1/admin/agents/{id}/permissions/{perm}`
  (`AdminUser`, body `{granted}`): the target must be an agent (404 otherwise), an unknown
  permission is 422, the agent's users row is locked FOR NO KEY UPDATE first (as a status change:
  two toggles, and a toggle and a deactivation, run one after the other), a request for the
  state the agent is already in writes no row and no audit row, otherwise one audit row
  `staff.set_permission` whose before and after hold `permissions`, the sorted names joined by
  commas. `GET /v1/admin/agents` items carry `permissions`; `GET /v1/admin/me` (`PanelUser`)
  answers `{id, role, permissions}`.
- **Permissions on the routes (#724, `staff/permissions.py`).** Every `/v1/admin` route makes
  exactly one of three decisions, and `tests/test_staff_route_permissions.py` fails CI on one
  that makes none or two:
  - a permission, through an alias of `require_permission(*any_of)`: `RequestsStaff`
    (`manage_requests`), `SupportStaff` (`support_chat`), `MoneyStaff` (`financial_actions`),
    `ProFeeStaff` (`edit_pro_fee`), `ProDecisionStaff` (`approve_pros`), `ProDocumentStaff`
    (`review_documents`), `ProReviewStaff` (either of the last two). An admin passes; an agent
    passes with ANY of the ones listed, else 403 `permission_required`;
  - `AdminUser`: the team (`/agents`), the resolution of a dispute, the hand-over of a chat, the
    release of the unattended requests, the search of the audit log (`/audit`);
  - `PanelUser` for any active staff member, and then the route is in `OPEN_TO_ANY_STAFF` with
    its reason: `me`, `home`, `staff`, `metrics`, the disputes' list and detail.

  A new route also goes in that test's table (`ROUTES`), which calls it as an admin, as an
  agent with one permission, as one with all the others, as a suspended one, a customer, a pro
  and nobody, and proves a refused call leaves nothing: no row, no read marker, no audit row, no
  email, no push, no slot of a limit. So a limit in front of a route takes the route's
  alias. The permissions are read from the database on every request, after the account's own
  checks (401; 403 `password_change_required`; 403 `forbidden`) and before the route runs:
  one taken away is refused at the next request. A refusal logs `staff_permission_refused` (the
  staff id and the permission names).

- **A write asks again (#909).** The route's check comes before the write waits on a row, and an
  admin can turn the permission off meanwhile. So a write that a permission opens calls
  `AgentPermissions.current_holder(user_id, *any_of)`, with its route's permissions, in its own
  transaction and before it decides or writes anything. That share-locks the caller's users row
  until the commit and then reads the permission; a change of one locks that row first, so it is
  seen, or it waits, whether the write waits for its own row before this or after. Decide with
  the account it returns, never the token's. The same test file runs every write of `ROUTES`
  against a permission lost after the check, and pins that order; the one exception is a chat's
  read marker, the caller's own.
- **Work is given to who can do it (#909).** Naming another agent, a write share-locks their users
  row, then reads their permissions: 422 `assignee_lacks_permission` for a support chat without
  `support_chat` and a follow-up without `manage_requests`. An admin always can. For the pickers
  (#726), `GET /v1/admin/staff?permission=` lists who can be given either, to an admin only: who
  holds what is not an agent's to read. What an agent already has stays theirs when they lose the
  permission: the admins see their chats on the badge and their open requests on the home.
- **Their own pro profile (#724).** A pro who became staff keeps their pro profile, and someone
  else on the team acts on it. The decision on it, the review of its documents and its fee
  override answer its owner 403 `own_pro_profile_not_allowed`, an admin too, whatever they ask,
  and write nothing (`pros/review.py`, `pros/fee_override_service.py`). They still read it. A
  new staff route that changes a pro takes the same rule: that test calls, as the profile's
  owner, every one of `ROUTES` that writes a `pro_*` table or is under `/pros/{pro_id}`, the
  read apart.
- **Agents with no permission stored (#724).** An agent the API of before #723 made while that
  release was going out has no row, and is refused nearly the whole panel.
  `scripts/agent_permissions.py` finds and repairs them (`staff/backfill.py`): `check` lists
  them and writes nothing; `grant` gives one of them the defaults, audited, refuses an agent
  whose permissions an admin turned off, and does nothing for one who holds any. No migration
  does it: a person decides. When to run it: docs/railway.md, "Deploys".
- **Temporary passwords (#856).** The panel's way to make an agent. `POST
/v1/admin/agents/temporary` (`AdminUser`: the invite's body plus `temporary_password`) creates
  the account with the password the admin typed, hashed as every password, with the default
  permissions, and answers the invite's `AgentCreatedOut` with `invite` null and
  `invite_email_sent` false: nothing is emailed and `PANEL_INVITE_URL` is not needed. `PUT
/v1/admin/agents/{id}/temporary-password` (`AdminUser`, 204) sets a new one for an agent (an
  admin, the caller included, a customer, a pro or an unknown id is 404; a suspended agent gets
  it and stays suspended, and the reactivation then takes another one): under the agent's users
  row FOR NO KEY UPDATE it writes the hash,
  revokes every session and DELETES the agent's invites when none was accepted, so the link
  dies, the agent stops being "invited, never accepted" (#722) and a re-send is 409
  `invite_not_pending`; an accepted invite keeps its rows.
  - **A reactivation takes one too (#885).** The password the account had does not come back:
    whoever knew it would be in again. `POST /v1/admin/agents/{id}/reactivate` without
    `temporary_password` is a 422, and with it does what the reset above does, in the transaction
    that turns the account on. The account's own password typed again is 422 `same_password`:
    compared for a suspended agent only, under the row's lock, so no answer tells what an active
    agent's is. Nothing remembers the replaced one: the agent may choose it at the change.
  - **Who is named is decided before their row is asked for.** The caller holds their own users
    row FOR SHARE from the admin check on, so the reset, a deactivation, a reactivation and a
    permission turned on or off refuse an account that is not an agent on a plain read, with no
    lock (`StaffInviteService._lock_agent`), and only an agent's row is then taken FOR NO KEY
    UPDATE and read again: an agent promoted or deleted meanwhile is the same 404. An invite
    sent again does the same with its own lock, FOR UPDATE (#952). Taking the row of whoever was
    named first made two admins naming each other (or one admin naming themselves twice) wait on
    each other's share lock until Postgres ended one: a 500 where the 404 is promised (PR #877,
    `tests/test_staff_temporary_password_locks.py`).
  - **The state.** `users.must_change_password` and `temp_password_expires_at` (now +
    `staff.service.TEMPORARY_PASSWORD_TTL`: 7 days, a constant on purpose, not a setting), kept
    together by a CHECK and written only by `UserService`, with the hash, in one UPDATE:
    `set_temporary_password`, `set_own_password` (the change, the emailed reset, an invite's
    accept: they clear it) and `rehash_password` (the same password, so its kind stays).
    `users.types.password_state` is the one reading: `temporary`, `temporary_expired` or `own`;
    `GET /v1/admin/agents` items carry it as `password_state`.
  - **An expired one is a wrong password.** The login and the change answer the wrong
    password's own 401 `invalid_credentials`, decided after the one Argon2 verify and before
    any lock, so neither the answer nor its cost confirms the password. Sessions are not ended
    at the expiry: they reach what the gate leaves them, and cannot finish the change.
  - **The gate.** `get_current_user` (every route's dependency, directly or through a role
    alias) answers 403 `password_change_required` while the account's row says
    `must_change_password`: read at each request, never from the token, so an admin's new
    temporary password holds a token that names no session at once, and choosing a password
    lifts it at once. `get_optional_user` reads such an account as anonymous. Only `GET
/v1/auth/me` and `POST /v1/auth/password/change` take `AuthenticatedUser`
    (`permissions.PASSWORD_CHANGE_ROUTES`); the refresh and the logout take the refresh token.
    `UserOut.password_change_required` says it at login, refresh and `/me`.
  - **The change.** `POST /v1/auth/password/change` (`{current_password, new_password}`, any
    account): the new password passes the registration's rule, the current one is checked as a
    login checks it, the same one again is 422 `same_password`; then, under the users row FOR
    NO KEY UPDATE and with the hash read again, it writes the new hash, clears the temporary
    state, revokes every session and answers a new one (`AuthResponse`). Limited per caller
    address (`AUTH_RATE_LIMIT_REQUESTS`) and per account (`LOGIN_RATE_LIMIT_PER_EMAIL`), every
    try counted; no new variable.
  - **The emailed reset** does not serve an account whose password is still temporary: `forgot`
    sends nothing and `reset` refuses a code that exists, as for an unknown email (the mailbox
    would get in without the temporary password, and past its expiry).
  - **Audit and logs.** `staff.create_with_temporary_password`, `staff.set_temporary_password`
    and `staff.reactivate` (`record`: the admin), `user.change_password` (the account):
    the role, the password's state, its expiry and the removed invites' count and open id.
    Never a password or a hash, in a row, a log, a response or an error.
  - **A password outside the length rule says the limit, on these four routes only.** The
    change's `new_password` and the three `temporary_password` fields are checked by the service
    (`auth.errors.check_new_password_length`), not the schema: the 422 keeps `validation_error`
    and its message and adds `error.min_length` (the `PASSWORD_MIN_LENGTH` in force) or
    `error.max_length` (128), one and never both, absent from every other 422
    (`PasswordLengthError`, whose `detail()` answers a subclass of `ErrorDetail`; a member that
    is None is left out). Registration, the emailed reset and the invite keep the plain
    `PasswordTooShortError`: their bodies are what the apps in use read. Text with no UTF-8
    form (a lone surrogate, which JSON can carry and the hasher cannot encode) is refused by
    the same check, before its length, with the plain 422 (#882). A schema refuses it only in
    a `str` field with a length or a pattern: a plain one lets it through.
- **No HTTP cache keeps a token (#882).** The auth router is a `NoStoreRoute`
  (`app/middleware.py`): every answer of its routes, errors included, says
  `Cache-Control: no-store`. Use the same route class for any route that answers an
  `AuthResponse` (`tests/test_auth_api.py` lists them).
- **Staff activity and audit search (#727).** `app/modules/activity`, for admins (`AdminUser`,
  `NoStoreRoute`), reads only: `GET /v1/admin/agents/{id}/activity` (the `audit_log` rows one
  agent or admin wrote, any status; 404 for anyone else), `GET /v1/admin/agents/{id}/summary`
  (how many of each kind, and the cents of the disputes whose `resolved_by` they are, as
  decided) and `GET /v1/admin/audit` (everyone's rows, filtered). No other module imports it: it
  composes theirs, as the home board does.
  - **Not audited.** A row per look would bury what was done under who looked at it. Each read
    logs `audit_log_read` instead: the admin, whose rows or which filters, and the days; the two
    lists also log how many rows.
  - **Reasons.** `reason` is staff's free text (a dispute's resolution note among it, shown
    elsewhere only by the audited `GET /v1/admin/disputes/{id}`), so it may hold a contact.
    `AuditService.entries`, the one read of it, masks contacts (`redact_contacts`, #72) in a
    worker thread, and that read of a dispute masks the note the same way (one with no contact
    is shown as stored). The stored rows are never rewritten: since #984 `AuditService` masks
    every reason before it is stored (`without_contacts`: as typed when it has no contact, else
    masked until it is stable, so every column with the same note holds the same text), but a row
    written before, or by hand in SQL, holds what was typed. Another read of `reason` must mask it
    too.
  - **Kinds.** `kinds.py` puts every `AuditAction` in one of six kinds or in `WITHOUT_KIND` (an
    override of a payment, a tip or a payout account, and what an account's own holder did);
    `tests/test_activity_kinds.py` fails for a new action until it is in one. An action that sets
    the status of what it is about also goes in `STATUS_ACTIONS`: no other row's is answered.
  - **Chat messages.** `support_chat.message_sent` is one row a message: both lists leave it out
    until `include_chat_messages` (or, in the search, until that action is asked for), and the
    summary counts it apart, so a count is what its list shows.
  - **What a row shows.** Never `before` or `after`, which hold Stripe ids and idempotency keys:
    the status the action set, the reason, and a subject built from the owning modules' by-id
    reads (`subjects.py`, at most eight statements a page). A row whose thing is gone, or that
    was recorded by hand (docs/stripe-money.md), still lists.
  - **Order.** Last written first, by `audit_log.written_order` (#981): a number the database
    gives each row it inserts, the ones recorded by hand included (never set it). A change that
    waited for another's lock writes its row after that one's, so it has the higher number and is
    listed as the later (#871), also when the two times are equal or the clock went back. A row
    from before the numbers has none and is never given one (the log is append-only): those are
    the oldest, by `(created_at, id)`. `created_at` is the clock when the row is written, not the
    transaction's start (`AuditRepository.add`), and by hand it is the transaction's start.
  - **Cursor.** The last row's time and id, as before the numbers: its place is read by its id.
  - `from` and `to` are whole days in BUSINESS_TIME_ZONE, both inclusive, by `created_at`. The
    lists run on `ix_audit_log_written_order` and `ix_audit_log_actor_user_id_written_order`; the
    counts of a day (`count_since`, #795) are bound by the two indexes on `created_at`. A page of
    one person's rows is ordered by the person first (`AuditRepository.entries` says why): keep
    it, or the page of someone who left walks everyone's newer rows.
- **Orphan uploads (#191).** The cron `sweep_orphan_uploads` (`uploads/orphans.py`) lists `u/`
  and deletes uploads older than `ORPHAN_UPLOAD_MIN_AGE_HOURS` that no row references.
  `ORPHAN_UPLOAD_MODE` is `off`, `dry_run` (the default: counts only, in the
  `orphan_uploads_swept` log) or `delete`. One run is bounded by
  `ORPHAN_UPLOAD_SWEEP_TIMEOUT_SECONDS`; the next starts over. A new upload purpose or key
  column must be added to `REFERENCED_BY` or `SKIPPED` there; tests fail until it is.
- **Unpaid payments (#297).** The cron `cancel_unpaid_payments` (`payments/tasks.py`) closes
  payments still `requires_payment` or `failed` (never `processing`)
  `PAYMENT_UNPAID_CANCEL_AFTER_SECONDS` after their creation, every
  `PAYMENT_UNPAID_SWEEP_MINUTES`, a run bounded by `PAYMENT_UNPAID_SWEEP_TIMEOUT_SECONDS`.
  Each payment is checked under the locks request -> quote -> payment
  (`PaymentReconciler.close_unpaid`). With a PaymentIntent: canceled in Stripe after the
  commit (key `payment_intent_cancel:<payment id>:<updated_at micros>`, so a payment that
  changed is not answered with a refusal Stripe kept; reason `abandoned`), and the
  `payment_intent.canceled` webhook reopens the quote; Stripe refusing because the intent is
  processing, succeeded or canceled changes nothing. Without one and with no create ever
  attempted: canceled locally, the quote reopened the same way. A lost create (attempted, no
  intent stored) is only logged (`payment_unpaid_unresolved`). One `unpaid_payments_swept`
  summary per run.
- **Job auto-confirm (#67).** The cron `auto_confirm_jobs` (`jobs/tasks.py`) confirms, as the
  system (event `actor_id` NULL), the jobs still `completed` `JOB_AUTO_CONFIRM_AFTER_HOURS`
  (48) after `completed_at`, every `JOB_AUTO_CONFIRM_SWEEP_MINUTES`, a run bounded by
  `JOB_AUTO_CONFIRM_SWEEP_TIMEOUT_SECONDS`. One cut-off per run; batches by id; each job in its
  own transaction under its row lock, read again there (`JobAutoConfirmer.confirm_if_due`), so
  a `disputed` job (a problem open), one the customer confirmed meanwhile
  (`POST /v1/requests/{id}/job/confirm`, #66) or any other status is skipped. One
  `jobs_auto_confirmed` summary per run (confirmed, skipped, failed). The customer's view shows
  the deadline as `confirm_by` while the job is completed.
- **Transfers to the pros (#68).** `TransferService.release` (`payments/transfers.py`) moves a
  confirmed job's `pro_payout_cents` to the pro's Express account and the job to `paid_out`:
  the `transfers` row and its attempt are committed before any Stripe call (one row per job,
  key `transfer:<job id>`, group `request:<request id>`), and a retry first looks the transfer
  up in its group. Three callers, one path: the task `release_transfer`, queued after the
  customer's confirm and each auto-confirm (one try), and the cron `release_confirmed_jobs`
  (`payments/transfer_tasks.py`) every `TRANSFER_RELEASE_SWEEP_MINUTES`, up to
  `TRANSFER_RELEASE_BATCH_SIZE` jobs, a run bounded by `TRANSFER_RELEASE_SWEEP_TIMEOUT_SECONDS`,
  each job in its own session. An attempt with no outcome is another worker's for
  `TRANSFER_STUCK_PENDING_MINUTES`. One `transfers_released` summary per run (counts by
  outcome). `has_open_hold` holds a job with an open dispute (#75): release refuses it and the
  sweep's query leaves it out. Once a transfer's id is stored
  it is read again from Stripe, for a reversal whose event came first; the row keeps that need
  (`reversal_checked_at` NULL) until a read succeeds, and the cron `check_transfer_reversals`
  (same cadence, timeout and batch size) reads each such row by its stored id once
  `TRANSFER_STUCK_PENDING_MINUTES` have passed since its last try, least recently tried first,
  whatever the job's state. It never creates a transfer (#416 r2).
- **Disputes (#75).** `DisputeService.report` (`disputes/service.py`): the job's customer
  reports a problem while the job is `completed` and before `completed_at` plus
  `DISPUTE_WINDOW_HOURS` (unset: the confirmation window). Under the job's row lock the
  dispute (UNIQUE `job_id`: a second report returns the first), its photos and the move
  `completed -> disputed` commit together; then the pro's `job_disputed` push and
  `sanitize_dispute_photos` (the media copier, as for job photos). Text is redacted
  (`app.redaction`) and never logged; the pro sees photos' safe copies only and replies once.
- **Dispute resolution (#76).** `DisputeResolver.resolve` (`disputes/resolution.py`, admins
  only): `release` resolves at once and queues `release_transfer`, which pays the frozen payout
  and moves the job `disputed -> paid_out` as the deciding admin (`AdminDecision`); `refund`
  refunds the customer's total and moves the job to `refunded`; `partial` refunds
  `app.money.partial_refund_cents` and then pays `pro_release_cents` the same way. A refund's
  row (`refunds`, key `dispute:<id>:refund`, through `payments.refunds.RefundLedger`) and its
  attempt are committed before Stripe; a retry looks the refund up first. One
  `dispute.resolve` audit row per resolution (`AuditService.record`); staff reads in
  `disputes/staff.py` (the detail is audited, `dispute.read`).
- **Ratings (#78).** A pro's rating (the average of the published reviews' `overall`, one
  decimal, half up, `reviews/ratings.py::rounded_average`; None and 0 with none, never 0.0) and
  jobs completed (confirmed, paid out after a confirmation) are computed by query wherever a pro
  is shown: the public profile, quote cards, the job's pro card, dispatch's ranking, always
  through `reviews.ratings.ProRatings` (two grouped queries per list). Nothing is stored: the
  publication window passes without a write. `pro_profiles.rating_avg` and `jobs_count` stay in
  the table unread; never read or write them. The public profile (`GET /v1/pros/{id}` and its
  `/reviews`) shows only an approved pro with an active account, the same 404 for every other
  case, and never the photo (#53).
- **The web service (#409).** Routes the web app's server calls on a visitor's behalf
  (`POST /v1/interest`, `POST /v1/web/requests`) take `app.web_service.WebService`: `X-JFI-Web-Key` =
  `WEB_SERVICE_KEY` (constant-time compare, else 401 `invalid_service_key`), and only then the
  visitor's address from `X-JFI-Client-IP` for per-address limits. Never read a client's
  `X-Forwarded-For`; both headers are scrubbed from Sentry (`observability._CREDENTIAL_HEADERS`).
  Public routes the app and the web both call (the ZIP check, the waitlist join, the public
  support form, #643) count `caller_ip` (`app.web_service`, as the auth routes do): the
  forwarded address behind a valid key, else the socket's, never a 401.
  `POST /v1/web/requests` checks the key and caps the body (`Content-Length`,
  `WEB_REQUEST_MAX_BODY_BYTES`) before FastAPI reads it (`WebServiceBodyRoute`).
- **The client address behind Railway (#762).** `rate_limit.client_ip` reads `scope["client"]`.
  Unset, uvicorn fills it from `X-Forwarded-For` for the peers in `FORWARDED_ALLOW_IPS`. With
  `CLIENT_IP_HEADER` (`x-real-ip` on Railway, whose edge rebuilds `X-Forwarded-For`) uvicorn's own
  reading is off (`serve.build_config`) and `ClientIpHeaderMiddleware` (`app/client_ip.py`) takes
  the header's last value for peers in `FORWARDED_ALLOW_IPS` only (a deployment assumption, not
  proof of the edge: with the header set, staging, production and any Railway deployment (whatever APP_ENV says) refuse a list that trusts every
  address); any other peer, a missing header or a value that is no address keeps the socket's, and
  the two silent fallbacks log a throttled WARNING (`CLIENT_IP_WARN_INTERVAL_SECONDS`). Do not read a client address from a header in
  a route: use `client_ip`. The trust model: `docs/railway.md`. The "trusts every address" guard
  collapses each family's networks first (`0.0.0.0/1,128.0.0.0/1` is a `/0`, #817), with the space no peer
  connects from (`224.0.0.0/3`, `::ffff:0:0/96`, `ff00::/8`) counted as covered (#822); it never
  refuses a routable network, since the edge's range may be public. `client_ip` and the web
  service's forwarded visitor (`web_service.visitor_ip`) are bucket KEYS (`rate_limit.bucket_ip`):
  an IPv6 client is its /64, an IPv4 one its address; never store them as the client's address.
  **APP_ENV on Railway (#812):** `Settings` refuses to start when any Railway variable
  (`config.RAILWAY_MARKERS`) is set and APP_ENV is absent (`model_fields_set`, so the env or a
  `.env` both count): an absent one is `development` and would skip every staging/production
  check. It covers the api, the worker, alembic and the scripts (they all build `Settings`);
  nothing else was changed, and a machine with no Railway variable keeps the `development`
  default. An explicit `development` or `test` on Railway is refused too (#824) unless
  `ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY=true` (a scratch environment, on purpose). The repair
  scripts (`scripts/resolve_*`) load their settings through `staff_operator.load_settings`: an
  invalid one prints "the settings did not load, so nothing ran" (names only), not the
  "check the payment before running again" of a run that failed.
- **The public support form (#643, #714).** `POST /v1/support/public-tickets` counts per address
  and per email, and **fails closed** (`rate_limit.enforce_limit_closed`: Redis down or slower
  than `RATE_LIMIT_TIMEOUT_SECONDS` answers 503 `support_unavailable`, nothing stored or sent),
  unlike the callers of the unchanged `enforce_limit` (`app/rate_limit.py`, the auth limits
  among them), which fail open: each ticket costs a confirmation email on the account
  the password reset codes share. `SUPPORT_PUBLIC_CONFIRMATION_HOURLY_CAP` (default 5) and
  `SUPPORT_PUBLIC_CONFIRMATION_DAILY_CAP` (default 15, #753) cap the confirmations across all
  visitors per hour and per day (`ConfirmationBudget`, taken after the ticket is stored, the
  hour first: one slot per cap per email, and the day is not counted once the hour refused):
  past either the ticket stays, no email goes, and `support_confirmation_cap_reached` is logged
  (ticket id and the window, `hour` or `day`); a count that cannot be taken sends no email
  either. The defaults fit the free Resend plan (100 emails a day, shared with the password
  reset codes and the BDC alert: 20 replies + 15 confirmations leave ~65); raise both with the
  plan.
- **Staff replies to a ticket (#775, `support/replies.py`).** `POST /v1/admin/support/tickets/{id}/replies`
  (`SupportStaff`, `{body}` 1 to 2000 characters, plain text) stores the reply and emails it to the
  ticket's writer (a visitor's `contact_email`, an app user's account email; a deleted account is
  409 `no_recipient`). The reply, the ticket's move from open to in_progress (a closed ticket stays
  closed) and the audit rows are **committed before** the email goes, the reply already `sending`
  (a durable claim every other request sees); the outcome is recorded after: `sent`, `failed`
  (a DOCUMENTED Resend 4xx that proves the message was not accepted: the table
  `RESEND_ERRORS` in `integrations/email.py`, one row per documented (status, name)) or still
  `sending` (not known: a lost answer, a timeout, a 5xx, **a 409 idempotency answer**, an
  unparseable or unlisted answer; and a refusal of a RETRY, which says nothing about the first
  submission). `POST .../replies/{id}/resend` (claim and audit row committed first, again) sends a NEW attempt
  (a new provider key): from `failed`, or from `unconfirmed` (a `sending` older than
  `SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS`, shown and stored as such) only with
  `{"confirm_may_duplicate": true}`, audited as confirmed. **The api never sends the same key
  twice and never re-dispatches an unknown outcome**: a recent `sending` one is 409
  `reply_sending`, an `unconfirmed` one without the flag 409 `reply_unconfirmed`, a sent one 409
  `reply_already_sent`. A dispatch must start within `SUPPORT_REPLY_DISPATCH_START_LIMIT_SECONDS`
  of its request by the process's monotonic clock (checked as the last statement before the
  provider call), and the provider call is capped (4 x `RESEND_TIMEOUT_SECONDS`), so a `sending`
  older than the timeout has no dispatch in flight (`Settings` checks the inequality at startup);
  the database's clock only ends the wait, it never authorizes a dispatch. The provider key is
  `support-ticket-reply:<reply id>:<attempt>`. A try's outcome is recorded only for its own claim (attempt AND `claim_seq`
  token, moved by every claim): a late answer of an older claim never overwrites a newer one,
  and every UPDATE of the reply row carries that guard (a test fails on any other). The full
  state x event table is in `support/replies.py`.
  `EmailSender.send` takes `reply_to`: always `SUPPORT_REPLY_TO`, a setting, with the ticket's
  token added while `SUPPORT_INBOUND_ENABLED` is on (#878), never typed text; the
  subject and topic line are fixed words by topic and language (a visitor's `contact_locale`, an
  app user's `locale`), so nothing the writer or staff typed reaches a header. Per ticket
  `SUPPORT_REPLY_MAX_PER_TICKET` (20) and per staff member per rolling day
  `SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF` (5; startup refuses one above the cap on all staff, #829):
  429 `ticket_reply_limit` / `staff_reply_limit`. The per-staff limit counts EMAILS (a first send
  and every resend, from the audit rows of that actor, `AuditService.count_by_actor_since`), in
  the resend path too (#829): a resend that only checked the shared cap let one member spend the
  day's whole cap on resends while their own count stood at 1. Per reply, `SUPPORT_REPLY_MAX_ATTEMPTS`
  (3, the first send included): the next resend is 409 `reply_attempt_limit`, nothing sent. Both
  are exact under concurrency (the ticket's or the reply's row lock, the staff member's users row
  FOR SHARE (#909), then a per-staff advisory lock held to the commit, so one staff member's sends
  and resends count and claim one at a time across tickets). A refused (certain) attempt still
  takes its slot in both counts: Resend's pages do not
  say that refused requests are not counted against the quota, so none is assumed. The public form
  refuses an address whose part before the @ is not ASCII (new tickets only), the rule
  `SUPPORT_REPLY_TO` follows. All staff
  together are capped per rolling day by `SUPPORT_REPLY_DAILY_CAP` (20, #818): 429
  `support_reply_daily_cap`, counted under an advisory lock taken after all of those (the
  free Resend plan's 100 a day is shared with the reset codes and the public form's
  confirmations; raise it with the plan). EVERY new attempt that calls the provider takes a slot,
  in the transaction that claims it: a first send, a resend of a failed reply, a confirmed new
  attempt of an unknown one; a replay and a refused resend take none. The count is of AUDIT rows
  (`support_ticket.reply` and `.reply_resend`, `AuditService.count_all_since`): append-only and
  untouched by an account deletion, so deleting replies never gives a slot back, and an unknown
  outcome keeps its slot. (A Redis counter like the public form's `ConfirmationBudget` would
  forget on a flush and could not share the claim's transaction; the replies table is erasable.) `SUPPORT_REPLY_TO` must be
  exactly one plain email address (no list, display name, quoted part or line break), checked at
  startup.
  An `Idempotency-Key` (per staff member) makes a retry answer the first reply (200) and send
  nothing. The body and the address are never logged or audited. Account deletion deletes the
  replies on the user's tickets (`support.erasure`); no foreign key cascades. It updates the
  tickets FIRST and deletes the replies after (#818): a reply in flight holds its ticket's row
  lock, so the UPDATE waits for it and the DELETE then finds it.

## Platform fee (#611)

The platform's take rate is per pro and fixed on the quote. `PlatformFeeService.rate_for(pro_id)`
(`fees/service.py`) is the one answer. The order: the pro's fee override first
(`pro_profiles.fee_override_bps`, #715: NULL for none, 0 is a rate, never clamped to the base, read
fresh as a column through `ProService.fee_override_bps`); then the tier while the switch is on; then
the base. Only the staff route writes the override, and it stays on a deleted pro's profile (see
"Fee override" below). Without an override: the flat `platform_take_rate_bps` while the setting
`platform_fee_tiers_enabled` is not exactly `true` (seeded `false`; anything else reads as off and
logs `setting_invalid`, the key only); with it on, the pro's `pro_fee_tiers` row for the current
UTC month, else the previous month's, never above the base; no row or a NULL tier is the base. A
malformed base raises `SettingMalformedError` (503) with the switch on or off. The opportunity
detail's `take_rate_bps` and the quote use it; the quote stores it in `quotes.take_rate_bps` when
it is created, and the payment uses that stored rate and never reads the setting again. Only a
quote without one (made before #611, or by the API still running during its deploy) reads the
current `platform_take_rate_bps`. `pro_fee_tiers` is only written by a later part (the monthly
recompute); `split_amount` is still the only split. Other modules reach the fees through the
service only.

**Fee override (#716).** `POST /v1/admin/pros/{pro_id}/fee-override` (`pros/fee_override_service.py`,
`ProFeeStaff`: an admin or an agent with `edit_pro_fee`, #724; `NoStoreRoute`) is the only
writer of `pro_profiles.fee_override_bps`: a rate in basis points, or null to clear, and a
reason of 10 to 300 characters counted once its contact details are masked (only the masked
text is kept). What each role may set is `pros/fee_override.py`, constants
in code and never the column's CHECK (0 to 10000): an agent 500 to 1500, and only over an override
that is empty or already in that range; an admin 0 to 2500, over any; every value a multiple
of 10. The maximum is the policy's, for every role: at 10000 a payout is 0 and the job can neither
be transferred nor have its dispute resolved. One transaction: the profile FOR UPDATE, then the
caller's account and permission as last committed (`AgentPermissions.current_holder`: the role
decided with is that read's, never the token's), their own pro profile (403
`own_pro_profile_not_allowed`, an admin too, #724), the role rule (403
`fee_override_not_allowed`), a deleted pro (409 `pro_deleted`),
then the column and its `audit_log` row (`pro_profile.set_fee_override`: the old and the new
rate, the reason) together. The same value again writes nothing. It applies to quotes
created after its commit; a quote without a stored rate still reads the base, never the override.
Logs carry ids only, never a rate or the reason; no answer to a pro or a customer carries the
override. A rate above 1500 contradicts Terms 7.2 and Pro Agreement 4.3 until they are revised
(#684), and one below about 300 loses money after Stripe's card fee: raise a limit only with both.

## Stripe webhooks (#40, #280)

`POST /v1/webhooks/stripe` (platform events, `STRIPE_WEBHOOK_SECRET`) and
`POST /v1/webhooks/stripe/connect` (the connected accounts' events, its own
`STRIPE_CONNECT_WEBHOOK_SECRET`; `CONNECT_EVENT_TYPES` only) verify the signature on the raw
body, store each event once in `webhook_events` and queue it; the worker runs the handler from
`webhooks/handlers.py` in a savepoint and commits. A handler never commits, raises to be run
again, and announces pushes through `AfterCommit`. `account.updated`
(`payouts/webhook_handlers.py`) never trusts the event: under the profile's row lock it reads
the account from Stripe (`store_payouts_enabled`, shared with the payouts status) and tells an
approved pro once payouts turn on. An account no profile holds is acknowledged.

## Email answers to support replies (#878)

`POST /v1/webhooks/resend/inbound` (`support/inbound.py`, whose doc has the whole order) stores a
person's email answer to a staff reply on its ticket. Behind `SUPPORT_INBOUND_ENABLED`, off by
default: 404, and the outbound `Reply-To` is the plain mailbox.

- **An address is compared as it reads** (`support/addresses.py`): what does not show is taken out
  when it is read, and `reads_as_ours` compares its letters and digits alone, with a tag after a
  plus or without. A letter that only looks like one of ours (of another alphabet, say) can still
  pass: the panel says that the sender is not verified. Ours are the addresses of
  `SUPPORT_REPLY_TO` and `EMAIL_FROM` and the ones `SUPPORT_OWN_ADDRESSES` lists (#986): one set,
  `InboundConfig.own_addresses`, for the sender that is dropped and for the quote that is left out.
- **The token is the only key.** `support_tickets.reply_token` (128 random bits) goes out in the
  `Reply-To` (`support/addresses.py`) and is matched among the recipients. Never match on the
  sender's address, the subject or a ticket id: anyone can write those. Never log the token, put
  it in a URL or return it from the api. Only a NEW reply makes one, under the ticket's row lock;
  a resend holds the reply's row and must never write the ticket (the account deletion takes the
  tickets first, then the replies).
- **The event has no body.** `integrations/resend_inbound.py` reads the content from Resend with
  its own key, with no transaction and no lock held. Resend's field names are in that module,
  from its docs: check them there before changing one.
- **Dropped is 200.** Every mail the api does not store is answered like one it stored, stores
  nothing, and logs a reason and the provider's email id. Only what a later delivery can fix is a
  503 (the provider down, everyone's reads of the hour spent). Never send anything back to the
  sender.
- **A ticket's reads are counted in mails, not in deliveries.** `rate_limit.admit_closed` lets a
  mail in or refuses it in one step: one let in keeps its place while Resend delivers it again, and
  every copy of one refused is refused too, until the ticket has room again. Never two counters,
  one per mail and one per ticket: between them a copy passes for a mail that was let in.
- **Not in `webhook_events`**, unlike Stripe's: an event names the person and holds the ticket's
  token, and most of them are mails that nothing is kept of. The unique `provider_email_id` makes
  a mail stored once.
- **Locks:** the ticket's row, then the hourly cap's advisory lock, and nothing else
  (`tests/test_support_inbound_races.py`). The caps on stored answers count audit rows, as the
  replies' daily cap does.
- **The text is a stranger's.** `support/inbound_text.py` keeps text only, in steps that are
  linear in its input, with no unbounded backtracking. It runs on the event loop, so what one
  crafted mail can hold up is bounded by `PARSE_INPUT_MAX`, `MARKUP_INPUT_MAX` and
  `MARKUP_STEPS_MAX`: measure before raising one. What one of them leaves unread is said, never
  guessed: the mail is stored as cut (`truncated`), with no text (`body` NULL) when nothing shows
  in the part that was read, for the answer may be in the rest. Only a mail read to its end is
  dropped as empty, or kept as a photo sent alone: a text part that was cut still counts when the
  HTML part is read in its place, unless that part holds words of the person's (a signature that
  is found, a phone's line or the quote of our mail is none). The panel shows the text as text.
  HTML is read as its standard reads it (a ">" in a quoted attribute ends no tag), and not with
  `html.parser`: `html_to_text` says why.
- **Taking the quote off errs on keeping it.** The first mail quoted decides: it goes only when it
  is of this thread and no words of the person's are found in it. Of this thread is a mail from
  our address (from our name, when no address is shown), and the sender's own to the ticket's
  address; "On ..., Ana wrote:" does not say to whom, and counts only when marked with ">" and
  with no third person's mail inside. People type "On Monday at 10:00 John Got It (help@...)
  wrote:" too: a line like it is a mail's only with nothing but our name and our address after the
  date, or with a short name and our address in "<...>". A mail passed on stays whole. What no
  rule can tell, and is taken off, is listed in the module's doc. A quote left in is noise, a
  sentence taken out is an answer nobody reads. So a block of HTML with a typed ">" at the start of
  a line is read line by line, as a text part is, and a tag that may start a line there does
  (`_IN_LINE` has the ones that do not; a style in doubt does). It never cuts a ticket's address in
  two (`with_whole_addresses`). A token says whose a quoted mail is, so it stays in the text until
  that is decided, and goes right after, before the text is cut to a length (`without_tokens`,
  `without_cut_token`): any ticket's, for the mail may name another one, with the address compared
  as it reads, there too (`_WRAPPED`). The signature of an HTML part errs on staying too:
  `_html_signature` looks for it with a reader of its own, which stops at the first element,
  attribute or style that is not on its short lists, or at a limit (`_SHOWN_MARKUP_MAX`,
  `_SHOWN_LINES_MAX`), and only the end of what is kept can go. Before one more is put on a list,
  look at what a browser does with it. A new mail app's form goes into
  `tests/test_support_inbound_text.py` first.
- **No text is null.** A mail of files where no text was found besides the quote (a photo sent
  alone) is stored with `body` null and `attachment_count`: the panel words it in EN and ES, and
  never says that the person wrote nothing. The names of a mail's files are never stored, served or
  logged, and what a mail app writes in the text in a file's place goes where it is known.

## Support tickets in the app (#783)

Whoever wrote a ticket reads it back in the app: `GET /v1/support/tickets/{id}` (their message and
the team's answers), three fields in `GET /mine` (`reply_count`, `last_reply_at`,
`has_unread_reply`) and `POST /{id}/read {up_to}`. `AppUser`: staff have the panel's routes.

- **The writer only.** `SupportTicketRepository.get_of_user` names the user in the statement.
  Somebody else's ticket, a visitor's and an unknown one are the same 404 `ticket_not_found`.
- **What they read of an answer** is its text, its time and the first name of who wrote it. Never
  the email's status, a staff id or address, or the reply token. The person's own email answers
  (#878) are left out: a mail shows that its sender has the token, not who they are.
- **The read position** (`user_last_read_reply_at`) is the time of an answer the app showed, named
  by its id and never "now", so one that commits meanwhile stays unread. One UPDATE moves it,
  forward only, and keeps `updated_at`, which staff read as the ticket's last change.
- **An answer's `created_at` is `clock_timestamp()` at its insert, under the ticket's row lock**,
  and so is a stored mail's: a thread's times follow the order of its commits. Never put either
  back on the column's default, the start of the transaction. An answer that waited for the lock
  would sort before one already read and never show as unread, and `needs_reply` would take the
  wrong one for the last (`tests/test_support_ticket_answer_order.py`,
  `tests/test_support_inbound_races.py`).
- **The push** (`support_reply`, MESSAGES group, `/support/tickets/<id>`) goes for each new answer,
  whatever became of its email, but after that one try has ended: before it, a slow Redis would use
  up the time the email has to start in. It goes when recording the email's outcome fails too.
  Only the request that wrote the answer queues it. **Never queue it on a replay** (the panel's
  retry with the same key): the worker forgets a message id after `PUSH_TICKET_TTL_SECONDS`, so a
  later retry would push the same answer again. A request killed between its commit and its push
  loses that push; the answer is in the app all the same. None on a resend, none to a visitor.
  Fixed words, never the text.

## Tests

`pytest` with `asyncio_mode = auto`; `tests/conftest.py` builds the app from explicit settings
and an `httpx` ASGI client, without a database. Replace dependencies with
`app.dependency_overrides`. No real network calls.

Tests that touch the database take the `db_session` fixture (an `AsyncSession`). The first one
creates `<dbname>_test` next to `DATABASE_URL`'s database (e.g. `jack_test`) and migrates it to
head; the dev database is never written. Each test runs inside a transaction that is rolled
back afterwards, so its rows are gone in the next test, even if it called `commit()`. Tests
without `db_session` still run without Postgres. Expect a constraint violation with
`pytest.raises(IntegrityError)` inside `session.begin_nested()`, as `tests/test_schema_core.py`
does.

## Commands (from apps/api)

```sh
uv run python -m app.serve                       # API on HOST:PORT from .env
uv run arq app.worker.WorkerSettings --custom-log-dict app.observability.WORKER_LOG_CONFIG
uv run alembic upgrade head
uv run python -m scripts.seed_categories          # inserts missing launch categories (seed_data.json); never updates a row
uv run python -m scripts.seed_service_areas       # inserts missing served ZIPs (service_areas/seed_data.json: South Florida, Broward active, #9); never updates a row
uv run python -m scripts.backfill_address_geocodes # gives the addresses without a point theirs (#384): a dry run that counts; --apply asks Mapbox (billed, needs GEOCODE_ON_SAVE=true)
uv run python -m scripts.create_staff_user        # creates an admin or agent (asks; password via getpass), or --promote an account; --help
uv run python -m scripts.agent_permissions        # check: the agents with no permission stored (read-only); grant --agent <user id> --operator <admin email> [--reason ...] (asks; --yes): the defaults to one of them; --help
uv run python -m scripts.resolve_payout_account   # staff settle a 409 payouts_needs_review: --pro <profile id> --adopt <acct_...> or --allow-new, --operator <admin email> [--reason ...] (asks; --yes); --help
uv run python -m scripts.resolve_payment_intent   # staff settle a 409 payment_needs_review: --payment <payment id> --adopt <pi_...> or --allow-new, --operator <admin email> [--reason ...] (asks; --yes); --help
uv run ruff check . && uv run ruff format --check . && uv run mypy . && uv run pytest
```
