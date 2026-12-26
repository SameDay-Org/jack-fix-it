# Railway

Staging and production run on Railway Pro (ADR 0001): one project, two environments.

| Environment | Deploys from | Visibility                     |
| ----------- | ------------ | ------------------------------ |
| staging     | `develop`    | Public domains for api and web |
| production  | `main`       | Private until launch (D20)     |

## Services

Railway reads each service's settings from a config file in the repo. The files have custom
names, so set **Config-as-code file path** in every service's settings.

| Service  | Root directory      | Config file path                | Builder    | Start                               | Healthcheck   |
| -------- | ------------------- | ------------------------------- | ---------- | ----------------------------------- | ------------- |
| api      | `/apps/api`         | `/apps/api/railway.api.json`    | Dockerfile | `python -m app.serve`               | `/health`     |
| worker   | `/apps/api`         | `/apps/api/railway.worker.json` | Dockerfile | `arq app.worker.WorkerSettings ...` | none          |
| web      | `/`                 | `/apps/web/railway.json`        | Railpack   | `pnpm --filter @jack/web start`     | `/api/health` |
| Postgres | Railway Postgres 16 | -                               | -          | -                                   | -             |
| Redis    | Railway Redis       | -                               | -          | -                                   | -             |

- **redis-location** is a second Redis, for the pros' live positions and what comes from them
  only (#350): routes, and each job's last live update sent (#596). api and worker use it:
  no volume, no backups, its own start command. See "Live positions" under the api variables.
- **api** runs these as its pre-deploy command, in order, on every deploy:

  1. `alembic upgrade head`
  2. `python -m scripts.seed_categories`
  3. `python -m scripts.seed_service_areas`

  The first failure stops the deploy and the previous version keeps serving. Railway's config
  schema allows a single pre-deploy entry, so `railway.api.json` chains them with `&&` in one
  `sh -c` string. The seeds are explained in step 8 of the first-time setup.

- **worker** uses the same image with ARQ as the start command, restart policy `ALWAYS`, and
  no healthcheck. It runs no migrations. A worker task that needs a new table must ship after
  the migration that creates it.
- **web** uses the repo root as its root directory because the build installs the whole pnpm
  workspace (`@jack/shared` and `@jack/mascot` are workspace packages). Node comes from `.nvmrc`,
  pnpm from `packageManager`.
- Watch patterns (in the config files) stop unrelated changes from redeploying a service:
  api and worker `/apps/api/**`; web `/apps/web/**`, `/packages/shared/**`, `/packages/mascot/**`,
  `/pnpm-lock.yaml`.

## Variables

Set them per environment in the Railway dashboard. Values that point to another service use
reference variables so they follow that service automatically. Secret values never enter the
repo; their names are listed, commented, in `apps/api/.env.example` with the task that adds
them.

Secret means the value is a credential: it lives only in Railway, never in the repo, and only
a human sets or changes it. Values the api and worker share are easiest to set once per
environment as **shared variables** referenced from both services, so the two never drift apart.

### api

| Variable                           | Value                                                                       | Secret          | Source     |
| ---------------------------------- | --------------------------------------------------------------------------- | --------------- | ---------- |
| `APP_ENV`                          | `staging` or `production`; REQUIRED on Railway (#812)                       | no              | D3.1 (#22) |
| `LOG_LEVEL`                        | `INFO`                                                                      | no              | D3.1 (#22) |
| `PORT`                             | `8000` (set it explicitly so web can reference it)                          | no              | D3.1 (#22) |
| `DATABASE_URL`                     | `${{Postgres.DATABASE_URL}}` (normalized to asyncpg by the app)             | yes (reference) | D3.1 (#22) |
| `REDIS_URL`                        | `${{Redis.REDIS_URL}}`                                                      | yes (reference) | D3.1 (#22) |
| `CORS_ORIGINS`                     | empty until a browser calls the API directly                                | no              | D3.1 (#22) |
| `SENTRY_DSN`                       | per environment                                                             | no              | D3.1 (#22) |
| `FORWARDED_ALLOW_IPS`              | the addresses Railway's proxy connects from; confirm at first setup         | no              | D4.4 (#28) |
| `CLIENT_IP_HEADER`                 | `x-real-ip` on Railway, see below; unset: `X-Forwarded-For`                 | no              | #762       |
| `RATE_LIMIT_TIMEOUT_SECONDS`       | optional; `0.5` by default                                                  | no              | D4.4 (#28) |
| `JWT_SECRET`                       | required; random, at least 32 characters                                    | yes             | D4.2 (#25) |
| `RATE_LIMIT_KEY_SECRET`            | required; random, at least 32 characters, one per environment               | yes             | #137       |
| `WEB_SERVICE_KEY`                  | required; random, at least 32 characters; the web's own key, the same       | yes             | #409       |
| `REFRESH_ROTATION_SECRET`          | required; random, at least 32 characters, one per environment               | yes             | #152       |
| `PANEL_INVITE_URL`                 | the panel's invite page (https); unset: no invites, see below               | no              | #721       |
| `STAFF_INVITE_TTL_SECONDS`         | optional; `259200` (72 hours) by default                                    | no              | #721       |
| `STAFF_INVITE_DAILY_LIMIT`         | optional; `5` invites per agent per 24 hours by default                     | no              | #721       |
| `HOME_QUEUE_TARGET_MINUTES`        | optional; `15` by default: see the panel's home board below                 | no              | #777       |
| `HOME_DISPUTE_TARGET_HOURS`        | optional; `24` by default                                                   | no              | #777       |
| `HOME_TICKET_TARGET_HOURS`         | optional; `24` by default                                                   | no              | #777       |
| `HOME_PRO_PENDING_TARGET_HOURS`    | optional; `48` by default                                                   | no              | #777       |
| `BDC_ALERT_EMAIL`                  | one plain address told of new live chats; unset: no email, see below        | no              | #737       |
| `BDC_ALERT_LOCALE`                 | optional; that email's language, `en` (default) or `es`                     | no              | #737       |
| `REFRESH_REUSE_GRACE_SECONDS`      | optional; `30` by default                                                   | no              | #152       |
| `TWILIO_ACCOUNT_SID`               | required                                                                    | no              | D4.3 (#26) |
| `TWILIO_AUTH_TOKEN`                | required                                                                    | yes             | D4.3 (#26) |
| `TWILIO_VERIFY_SERVICE_SID`        | required                                                                    | no              | D4.3 (#26) |
| `RESEND_API_KEY`                   | required                                                                    | yes             | D4.3 (#27) |
| `EMAIL_FROM`                       | required; e.g. `Jack Fix It <no-reply@…>` on a domain verified in Resend    | no              | D4.3 (#27) |
| `S3_ENDPOINT_URL`                  | required                                                                    | no              | D6.2 (#35) |
| `S3_BUCKET`                        | required                                                                    | no              | D6.2 (#35) |
| `S3_ACCESS_KEY_ID`                 | required                                                                    | yes             | D6.2 (#35) |
| `S3_SECRET_ACCESS_KEY`             | required                                                                    | yes             | D6.2 (#35) |
| `S3_REGION`                        | `auto` (the default) for Cloudflare R2                                      | no              | D6.2 (#35) |
| `STRIPE_WEBHOOK_SECRET`            | optional until the Stripe endpoint exists; unset, the webhook gives 503     | yes             | D7.3 (#40) |
| `STRIPE_CONNECT_WEBHOOK_SECRET`    | the Connect endpoint's own secret; unset, `/stripe/connect` gives 503       | yes             | #280       |
| `GOOGLE_MAPS_API_KEY`              | optional until #14; without it `POST /v1/geo/reverse` answers 503           | yes             | #215       |
| `STRIPE_SECRET_KEY`                | required; `sk_test_` until launch: a live key works in production only      | yes             | D7.1 (#39) |
| `STRIPE_PUBLISHABLE_KEY`           | only a `pk_` key (`pk_test_` until launch); unset, payment gives 503        | no              | #58        |
| `PUBLIC_API_URL`                   | required; https, e.g. `https://${{api.RAILWAY_PUBLIC_DOMAIN}}`              | no              | D7.1 (#39) |
| `ORPHAN_UPLOAD_MIN_AGE_HOURS`      | optional; `24` by default; a shared variable (see below)                    | no              | #191, #298 |
| `JOB_PHOTO_ATTACH_MAX_AGE_MINUTES` | optional; `720` by default, at most half the hours above; a shared variable | no              | #298       |
| `CHAT_ORIGINAL_KEYS`               | JSON `{"<key id>": "<base64 32-byte key>"}`; see "Chat originals" below     | yes             | #72        |
| `CHAT_ORIGINAL_ACTIVE_KEY_ID`      | the key id of `CHAT_ORIGINAL_KEYS` new originals are sealed with            | no              | #72        |
| `CHAT_ORIGINAL_RETENTION_DAYS`     | optional; `90` by default                                                   | no              | #72        |
| `LOCATION_REDIS_URL`               | `redis-location`'s private URL (see below); unset, positions give 503       | yes (reference) | #350       |
| `LOCATION_REDIS_RECHECK_SECONDS`   | optional; `60` by default                                                   | no              | #350       |
| `LOCATION_REDIS_ASSUME_EPHEMERAL`  | optional; only for a Redis that refuses `CONFIG GET` (see below)            | no              | #350       |
| `MAPBOX_ACCESS_TOKEN`              | a secret server token; unset, `GET /v1/jobs/{job_id}/route` answers 503     | yes             | #351       |
| `GEOCODE_ON_SAVE`                  | optional; `false` by default; see "Geocode on save" below before `true`     | no              | #384       |

"Required" means the API refuses to start in staging and production without it (the settings
validators in `apps/api/app/config.py`). Every other setting has a working default; the
non-secret ones are listed in `apps/api/.env.example`.

#### Stripe webhooks (#40, #280)

Two endpoints in the Stripe Dashboard (Developers > Webhooks), each with its own signing
secret; each route accepts only its own:

- **Platform:** `https://<api domain>/v1/webhooks/stripe`, events from this account:
  `payment_intent.processing`, `payment_intent.succeeded`, `payment_intent.payment_failed`,
  `payment_intent.canceled`. Its secret is `STRIPE_WEBHOOK_SECRET`.
- **Connect** ("Events on Connected accounts"):
  `https://<api domain>/v1/webhooks/stripe/connect`, event `account.updated`. Its secret is
  `STRIPE_CONNECT_WEBHOOK_SECRET`. The worker then reads the pro's Express account from
  Stripe and stores `payouts_enabled`, so an approved pro receives requests as soon as
  Stripe enables their payouts, and hears it by push. Any other event type sent there is
  stored as ignored.

Without a secret its route answers 503 and Stripe retries. Create the Connect endpoint after
the API that has the route is deployed.

#### Email answers to support replies (#878)

A person who answers a staff reply's email writes to `SUPPORT_REPLY_TO`. With
`SUPPORT_INBOUND_ENABLED=true` on the **api**, that answer also shows in the ticket: the reply's
`Reply-To` becomes `<local>+<the ticket's token>@<domain>`, Resend receives the mail and calls the
api, and the api reads the text from Resend and stores it. Off (the default), nothing changes: the
`Reply-To` is the plain mailbox and the webhook's path is a 404.

Do all of this for one environment in one sitting, once that environment has the api with this
route and the panel that shows the answers (#878, part 2): in production, after the release. A
webhook made earlier only gets 404s, and Resend turns off one whose deliveries all fail for days:
the switch would then go on, the answers would stay in the mailbox for its 30 days, and nothing
would say so.

**Which Resend account receives (decided, #916: the one account, on a domain apart).** The
account that sends also receives, never on `johngotit.com` itself: on the domain Resend gives the
account, `<anything>@<the account's name>.resend.app` (nothing to add to the DNS; production and
staging use it), or on a subdomain of ours, whose MX record is the subdomain's alone. Either way
the mail of the domain itself, `support@johngotit.com` included, goes where it went. A person who
answers a reply then writes to an address of that other domain, which their mail app shows. Steps
1 and 2 bring two risks to that account, with the switch still off:

- **The quota.** Received mail spends the same one as sent mail: the month's and, on the free plan,
  the 100 emails of the day. Anyone can write to a domain that receives, so on the free plan about
  100 mails from a stranger stop the password reset codes until midnight UTC. A paid plan has no
  daily limit, only the month's.
- **The key.** The one that reads received mail can do anything on its account: read the emails
  already sent, reset codes included, and create more keys. Guard it as what it is, a key to the
  whole account.

And two variables of the **api** change with the switch, in the same change as the three below:

- **`SUPPORT_REPLY_TO`** becomes an address of the domain that receives, with any part before
  the @ (`support@<the account's name>.resend.app`). Never before the switch and never without
  it: off, a reply's `Reply-To` is that address as it is, with no token, and an answer to it
  reaches no ticket and no mailbox that anyone reads. Turning the switch off later puts the
  public mailbox's address back, in one change.
- **`SUPPORT_OWN_ADDRESSES`** (#986) lists `support@johngotit.com`, the address that the site and
  the app show. The api knows as ours the addresses of `SUPPORT_REPLY_TO` and `EMAIL_FROM` and the
  ones this lists; once the first is on another domain, a mail that claims to come from the public
  mailbox would otherwise show in its ticket as a person's answer. Several are separated by
  commas, 20 at most, each exactly one plain ASCII address: anything else stops the api and the
  worker at startup (unset: none).

In Resend:

1. **Receiving domain.** The domain of `SUPPORT_REPLY_TO` must be one Resend receives mail for:
   the account's own `.resend.app` one, which needs nothing, or a subdomain of ours (Domains > the
   domain > Receiving; its MX record points to Resend, and it is the subdomain's only one).
   Receiving is a catch-all: every address of that domain arrives, so the token's addresses need
   nothing of their own.
2. **API key.** API Keys > Create, permission **Full access**: a sending-only key cannot read
   received mail, and Resend has no permission that only reads. It is a second key, for
   `SUPPORT_INBOUND_API_KEY` alone; `RESEND_API_KEY` stays sending-only.
3. **Webhook.** Webhooks > Add: `https://<api domain>/v1/webhooks/resend/inbound`, event
   `email.received` and no other. Its signing secret (`whsec_...`) is
   `SUPPORT_INBOUND_WEBHOOK_SECRET`.

In Railway, on the **api** service only (the worker needs none of it), the five together in one
change:

| Variable                         | Value                                                         | Secret | Source |
| -------------------------------- | ------------------------------------------------------------- | ------ | ------ |
| `SUPPORT_INBOUND_ENABLED`        | `true`                                                        | no     | #878   |
| `SUPPORT_INBOUND_WEBHOOK_SECRET` | the webhook's signing secret, `whsec_...`                     | yes    | #878   |
| `SUPPORT_INBOUND_API_KEY`        | the Full access key; the api only reads received mail with it | yes    | #878   |
| `SUPPORT_REPLY_TO`               | an address of the domain that receives                        | no     | #775   |
| `SUPPORT_OWN_ADDRESSES`          | `support@johngotit.com`, the public mailbox                   | no     | #986   |

With the switch on, a service does not start without the two secrets, when `SUPPORT_REPLY_TO`'s
part before the @ is longer than 31 characters (the token is added to it, and an address allows
64), or when a read cap is below its stored cap (below). The worker checks the same, so never set
the switch there or as a shared variable: without the secrets the worker would stop too.

Then check it in that environment, production too: the webhook shows as enabled in Resend; reply
to a ticket from the panel, answer that email, and the answer shows in the ticket, which is open
again. To turn it off, set `SUPPORT_INBOUND_ENABLED=false`, put `SUPPORT_REPLY_TO` back to the
public mailbox's address in the same change, and disable the webhook in Resend: answers to
emails already sent still reach Resend's mailbox, and only that one (30 days). To turn it on again,
both variables and the webhook too, and check again.

What to know when it runs:

- **Which emails take answers:** every reply written with the switch on. One written before it has
  the plain mailbox, and still has it when sent again, unless the ticket got a new reply since: to
  take answers there, write a new reply.
- **What is stored:** the text (10,000 characters at most; the mail it quotes and the signature are
  left out where they can be told; only the first 50,000 characters of a mail are read, fewer when
  its formatting is very heavy, and the panel says when a text was cut), the sender's address as
  the mail claims it (nobody verified it, and letters that only look like ours, of another alphabet
  for example, can make one pass for ours), the time and how many files came with it. A mail of
  files where no text was found besides the quote, a photo sent alone, is stored with no text and
  its number of files. A mail in which nothing shows in the part that was read is stored with no
  text too, and the panel says that it was cut: the answer may be in the rest, so read that mail
  in the mailbox.
- **For how long the rest exists:** the whole mail, its files, and every mail the api drops are in
  Resend's mailbox for **30 days** (on the Free, Pro and Scale plans), **and nowhere after that**.
  Save elsewhere what has to last: a photo of damage, for example. (A mail above the quota is there
  without its text: below.)
- **What is dropped:** a mail with no ticket's token, or with the tokens of two tickets, for a
  ticket whose writer deleted their account, from a delivery system, from the address of
  `SUPPORT_REPLY_TO` or of `EMAIL_FROM` or one that `SUPPORT_OWN_ADDRESSES` lists (or one that
  reads the same: with a tag after a plus, or
  that differs only in capitals, accents, hyphens, dots, the style of its letters or characters
  that do not show) or from no address at all, marked as automatic, read to its end with no text
  and no file, too large to read (over 2 MB of text), one Resend does not give (below), a second
  copy, over a cap on stored answers, or over its ticket's reads of the day. Resend gets a 200 for
  each, and the api logs `support_inbound_dropped` or `support_inbound_over_cap` with Resend's
  email id and a reason. Nothing is ever sent back.
- **Caps** (optional variables, with their defaults): answers stored per ticket per rolling day,
  `SUPPORT_INBOUND_MAX_PER_TICKET_PER_DAY` (20), and for all tickets per rolling hour,
  `SUPPORT_INBOUND_HOURLY_CAP` (60). Read from Resend, stored or not: mails per ticket per rolling
  day, `SUPPORT_INBOUND_FETCH_MAX_PER_TICKET_PER_DAY` (40; one that Resend delivers again counts
  once), and reads for all tickets per hour, `SUPPORT_INBOUND_FETCH_HOURLY_CAP` (120), never below
  the first two. Over the hour's reads nothing is dropped: Resend gets a 503 and delivers again
  (below). The other `SUPPORT_INBOUND_*` limits are in `apps/api/.env.example`.
- **An answer over the hourly cap** (`support_inbound_over_cap`, reason `global_cap`, ERROR) may be
  of a person who did nothing wrong. Resend was told 200 and does not send it again by itself: an
  hour later, replay that event from the webhook's page in Resend, and it is stored.
- **A 503 to Resend** means the mail could not be read now: `support_inbound_content_unavailable`
  (ERROR: Resend is down, or `SUPPORT_INBOUND_API_KEY` is wrong, sending-only or of another Resend
  account), `support_inbound_reads_spent` (WARNING: the hour's reads are used up), or Redis is down.
  Resend delivers again for about a day, and turns off a webhook that keeps failing: after a long
  outage, look at the webhook's state there and replay what it missed. Either replay works only
  while Resend still has the mail, 30 days.
- **The quota** (above): received mail spends it with the switch off too. An answer that arrives
  above it never reaches its ticket, for Resend does not give its text, then or later: the api logs
  `received_email_gone` (ERROR, `email_above_quota`). Raise the plan, and ask that person to write
  again.

#### Chat originals (#72)

When the redactor masks a contact in a chat message, the API keeps what the sender typed,
encrypted (AES-256-GCM), for staff only (`GET /v1/admin/jobs/{id}/messages`, each read audited),
and the worker deletes it after `CHAT_ORIGINAL_RETENTION_DAYS`. Without `CHAT_ORIGINAL_KEYS`
the API still starts, logs `chat_original_key_missing` (WARNING) in staging and production, and
keeps **no** original (never plaintext). A malformed value stops startup; the error never shows
the key.

- Make a key (one per environment, never reused): `python -c "import base64, os;
print(base64.b64encode(os.urandom(32)).decode())"`. Set `CHAT_ORIGINAL_KEYS` to
  `{"2026-11": "<that value>"}` and `CHAT_ORIGINAL_ACTIVE_KEY_ID` to `2026-11`. Key ids are 1
  to 32 of `A-Z a-z 0-9 _ . -`.
- Rotate: add the new key to the JSON and point `CHAT_ORIGINAL_ACTIVE_KEY_ID` at it. Keep the
  old key until `CHAT_ORIGINAL_RETENTION_DAYS` have passed since the switch (the purge has then
  removed what it sealed); a key removed early makes those originals unreadable (`original:
null`, ERROR `chat_original_unreadable`).
- Only the api needs these; the worker's purge clears rows without decrypting.

#### Live positions (#350)

While a pro is on the way, the API keeps their latest position in Redis for
`PRO_LOCATION_TTL_SECONDS` and deletes it at the check-in. That is the whole retention only if
that Redis writes the position nowhere else, so the positions get a Redis service of their own,
`redis-location`, apart from `Redis` (the queue's, which stays durable):

- Create `redis-location` from the `redis:7` image, with no public networking (no domain, no
  TCP proxy). Define `REDIS_PASSWORD` on it yourself, as that service's own variable: a random
  hex value (`openssl rand -hex 32`), so it needs no escaping in a URL. It is not the Railway
  Redis template's `REDISPASSWORD`; nothing below reads that one.
- Start it with no RDB snapshot, no AOF and the slow log off. Railway runs a start command
  without a shell, so a bare `$REDIS_PASSWORD` would become the password itself, literally.
  The command starts a shell to read the variable and stops if it is empty:

  ```sh
  sh -c 'test -n "$REDIS_PASSWORD" || { echo "REDIS_PASSWORD is empty" >&2; exit 1; }; exec redis-server --save "" --appendonly no --slowlog-log-slower-than -1 --requirepass "$REDIS_PASSWORD"'
  ```

- No volume, no backups and no replica on that service: what it holds must end with the
  container. The API's check does not cover these three; they are the deployer's to keep.
- Set `LOCATION_REDIS_URL` on api and on worker to
  `redis://:${{redis-location.REDIS_PASSWORD}}@${{redis-location.RAILWAY_PRIVATE_DOMAIN}}:6379`.
  Never point it at `Redis`, the queue's. The worker's live updates (#596) read positions and
  routes there, and keep each job's last update sent.

The API asks that Redis what it keeps (`CONFIG GET save`, `appendonly`,
`slowlog-log-slower-than`) before a position goes in or out, and again every
`LOCATION_REDIS_RECHECK_SECONDS`. In staging and production:

| State of the positions' Redis | Log                                                         | Position routes            |
| ----------------------------- | ----------------------------------------------------------- | -------------------------- |
| `LOCATION_REDIS_URL` unset    | WARNING `location_redis_not_configured` at startup          | 503 `location_unavailable` |
| snapshots, AOF or slow log on | ERROR `location_redis_not_ephemeral` (`unsafe` lists which) | 503 `location_unavailable` |
| `CONFIG GET` refused          | ERROR `location_redis_unverifiable`                         | 503 `location_unavailable` |
| all three off                 | INFO `location_redis_ephemeral`                             | work                       |

Each refused request also logs ERROR `pro_location_refused` with the job id and the reason,
never a coordinate. The API starts in all four states, and On my way, check-in, start and every
other job step keep working. Fixing the Redis brings the routes back within the check interval,
with no redeploy. In development and test the positions use `REDIS_URL`'s Redis and the same
findings are only logged (WARNING).

`LOCATION_REDIS_ASSUME_EPHEMERAL=true` is only for a managed Redis that refuses `CONFIG GET`:
the deployer vouches that it keeps nothing (WARNING `location_redis_assume_ephemeral_set` at
startup, `location_redis_assumed_ephemeral` at the check). It never overrides a Redis that
answers that it keeps positions. Leave it unset on Railway.

The pro's route to the job's address (#351, `GET /v1/jobs/{job_id}/route`) is computed by
Mapbox with `MAPBOX_ACCESS_TOKEN` and kept for `ROUTE_CACHE_SECONDS` in `redis-location` too,
never in `Redis`: a route starts at the pro's position and ends at the customer's address.
Without the token that route answers 503 `route_unavailable` (WARNING `mapbox_not_configured`)
and nothing else changes; in the three refused states above it answers 503
`location_unavailable` (ERROR `job_route_store_refused`).

The worker's live updates of an ongoing job (#596: `send_live_update` on each stage change,
the `send_live_updates` cron every minute) read the same positions and routes, ask Mapbox for
the ETA, and keep in `redis-location` what each job was last sent: its stage, ETA minute and
time, for `LIVE_UPDATE_STATE_TTL_SECONDS`. Near the customer (#597) each position the api keeps
also queues `send_live_update_near`: within `LIVE_UPDATE_NEAR_METERS` of road left it sends an
update at most every `LIVE_UPDATE_NEAR_INTERVAL_SECONDS` per job, moved or not (4 a minute with
the defaults, the cron's included). That needs `LOCATION_REDIS_URL` and `MAPBOX_ACCESS_TOKEN` on
the worker too:

| On the worker                                    | Live updates  | Log, per update (a stage change; each job on the way, each minute; each position kept)                         |
| ------------------------------------------------ | ------------- | -------------------------------------------------------------------------------------------------------------- |
| `LOCATION_REDIS_URL` unset (staging, production) | none are sent | ERROR `live_update_guard_refused` (`not_configured`) and `job_live_store_refused`                              |
| that Redis refused by the check above            | none are sent | ERROR `live_update_guard_refused` and `job_live_store_refused`, with the reason                                |
| `MAPBOX_ACCESS_TOKEN` unset                      | stages only   | WARNING `mapbox_not_configured`; the updates carry no ETA                                                      |
| any of the four `APNS_*` credentials unset       | Android only  | INFO `live_update_apns_not_configured` (WARNING `apns_partially_configured` at startup when only some are set) |

A guard that cannot answer sends nothing, by design: an update is never worth a flood. The job
steps and the app's own live view are not affected.

The iPhone Live Activities get their updates from APNs (#597), with the `APNS_*` variables on the
**worker** (the api sends none). The topic is per activity: the app sends its build with the
activity's token (`app_variant`), and the worker adds that build's suffix to `APNS_BUNDLE_ID`
(`.dev`, `.preview`, none for production; `apps/mobile/app.config.ts`). When a job is confirmed,
cancelled or disputed, the minute's cron sends its activities an `end` (dismissed at once), then
deletes the tokens whose end APNs accepted or answered 410. It tries the others again each
minute, for at most 12 hours after the token was kept (ActivityKit's limit). A token APNs
answers 410 is deleted at once. Sentry's breadcrumbs name a push as `[apns]`, never its URL.

Verify after the first deploy, from a shell in `redis-location` (`railway ssh --service
redis-location`; the image has `redis-cli`, and the shell has the service's `REDIS_PASSWORD`):

```sh
redis-cli AUTH "$REDIS_PASSWORD"   # OK
redis-cli AUTH '$REDIS_PASSWORD'   # WRONGPASS: the literal text is not the password
for name in save appendonly slowlog-log-slower-than; do
  redis-cli --no-auth-warning -a "$REDIS_PASSWORD" CONFIG GET "$name"
done                               # save "" (empty line), appendonly no, slowlog-log-slower-than -1
```

Pass the password with `-a`: `redis-cli -u` turns the URL's empty user name into a failing
`AUTH "" <password>`, while the API's client sends the password alone. Then check that the
service has no volume, and that the api log shows `location_redis_ephemeral` after the first
position. Confirm the exact dashboard steps on the first setup and update this section.

Leave `HOST` unset: the default `::` listens on IPv6 and IPv4 on one socket. The private network
is IPv6, and the public proxy and the healthcheck connect over IPv4; Railway environments created
after 2025-10-16 also give `railway.internal` IPv4 addresses, with no published range (see "The
api's client address" below for why that matters).

#### Geocode on save (#384)

`GEOCODE_ON_SAVE` is `false` by default: each computed route then places the job's address
itself, with Mapbox's temporary geocoding (one more call per computed route, and nothing
kept). With `true`, the worker places each new request's address once, with Mapbox's
**permanent** geocoding (`permanent=true`), and keeps the point on the address row; the route
reads it and asks Mapbox for directions only. Setting it to `true` starts billed calls, so
it is a billing change: Cesar's decision in every environment, never Sentinel's, although the
variable is not a secret. Before setting it to `true`:

1. Cesar adds a payment method to the Mapbox account. Permanent geocoding is billed per
   request, apart from the temporary kind, and Mapbox refuses it to an account without one.
2. Set `GEOCODE_ON_SAVE=true` on api and worker (a shared variable), and give the worker
   `MAPBOX_ACCESS_TOKEN`: the api only queues the job, the worker makes the call. The
   customer's save waits for the queue at the most (`JOB_ENQUEUE_TIMEOUT_SECONDS`), never
   for Mapbox; the worker's call takes `MAPBOX_TIMEOUT_SECONDS` at the most.
3. Optional, once: fill the addresses made before, from a shell in the worker.
   `python -m scripts.backfill_address_geocodes` is a dry run that counts the addresses
   without a point: every one, whatever became of its request (open, cancelled, expired or
   done). With `--apply` each of them is one billed call (`GEOCODE_BACKFILL_BATCH_SIZE` ids
   per step, at most `GEOCODE_BACKFILL_PER_MINUTE` calls a minute). It stops when Mapbox is
   unavailable three times in a row and can be run again; a later run asks once more, and
   is billed once more, for each address that kept nothing, once that address's attempt
   window has ended (see below).

   `--apply` requires an interactive terminal and the typed count, because every call it
   makes is billed. That is an operational restriction, not an authorization boundary: an
   operator who controls the shell can still supply the count. Run it from an interactive
   shell: `railway ssh --service worker`, or a local terminal with the service's
   variables. Before Mapbox is asked anything it prints how many addresses it would send and
   that each one is billed, then waits for the operator to type that number. Without a
   terminal on standard input (a pipe, a file, a scheduled job), at the end of the input, on
   an empty line or on any other answer it exits 1 and asks Mapbox nothing. There is no
   `--yes` flag and no variable that skips the question. The run then asks about that many
   addresses at the most.

One caller at a time asks Mapbox about an address. The worker's job and the backfill both
claim the address in the queue's Redis (`REDIS_URL`, never `redis-location`) before the
call, and look at the row again once they hold the claim; a claim ends by itself a few
seconds after `MAPBOX_TIMEOUT_SECONDS`, so a holder that died blocks nobody. A claim is
coordination only, and can end under a holder still at work (paused, or its COMMIT late),
so the holder also marks the attempt in the same Redis before the call
(`geocode-address-attempt:<address id>`, a random token, no address data), and nobody asks
about that address again until the mark ends with `GEOCODE_ATTEMPT_WINDOW_SECONDS` (1800 by
default, at least 60, and longer than the claim or every geocode stops before its call):
one billed call per address per window. Nothing deletes the mark,
whatever the answer, so a backfill run within the window skips an address the run before
asked about. An address claimed or marked elsewhere is skipped (outcome `busy`): the worker
leaves it and the backfill counts it and moves on. If that Redis is unreachable the
backfill stops with exit 1 before asking about the address, and the worker's job fails
without asking.

A point is kept only when Mapbox places the address in its own state and ZIP. Anything else
keeps nothing and the route places that address itself, as with the switch off: WARNING
`address_geocode_not_kept` with the address id and the outcome (`no_result`, `mismatch`,
`unavailable`, `changed`), never the address or a coordinate. The job has one try, since
each run that reaches Mapbox is billed: one that a worker deploy interrupts is not run again
(ARQ logs it as cancelled, then as past its retries) and its address stays without a point.

Budget and abuse. One new request is one permanent geocoding call. What bounds the calls is
the request limiter, a rate bound and not a spending cap: `REQUEST_CREATE_LIMIT` creations
per customer per `REQUEST_CREATE_WINDOW_SECONDS` (10 an hour by default). It fails open when
its Redis is down (the availability policy of every limiter here), and there is no global
budget for the vendor across accounts and windows. The attempt marks live in the queue's
Redis: if it loses them within the window (a flush, a failover without persistence, an
eviction under a `maxmemory-policy` other than `noeviction`), each address asked about
within the window and still without a point can be asked about once more: one extra
billed call per address, bounded by the request limiter for the worker and by the typed
count for a backfill run; never a wrong point, since the write is conditional. So Cesar sets a spending alert in the Mapbox account before
turning the switch on. Turning it off takes the variable change and
the restart of api and worker that follows it: from then on no call is made, jobs already
queued included. It cannot undo a call already sent; the points kept so far stay in use.

`PANEL_INVITE_URL` (#721) is the panel's `/admin/invite` page, e.g. `https://<web domain>/admin/invite`
(no query or fragment): the invite email's link adds `#token=...`. Resend click tracking must stay off, or
the token passes through Resend's redirect.

**The panel's home board (#777).** `GET /v1/admin/home` marks a row urgent once it has waited
longer than its card's target: `HOME_QUEUE_TARGET_MINUTES` (a request nobody claimed, default
`15`), `HOME_DISPUTE_TARGET_HOURS` (an open dispute, `24`), `HOME_TICKET_TARGET_HOURS` (a support
ticket not closed, `24`) and `HOME_PRO_PENDING_TARGET_HOURS` (a pro waiting for the team's
decision, `48`). The page reads them from the answer (`target_seconds`), so a change needs only
the api's restart. Each is a whole number from 1 to 30 days (`43200` minutes, `720` hours): with a
value outside that the api does not start.

**Confirmation emails of the public support form (#714, #753).** `SUPPORT_PUBLIC_CONFIRMATION_HOURLY_CAP`
(default `5`) and `SUPPORT_PUBLIC_CONFIRMATION_DAILY_CAP` (default `15`) cap the confirmation emails
the form sends across all visitors; past either the ticket is still stored and no email goes. The
defaults fit the free Resend plan (100 emails a day and 3,000 a month, shared with the password
reset codes and the BDC alert): raise both caps when the plan is upgraded.

**The free plan's daily email budget (100 a day).** `SUPPORT_REPLY_DAILY_CAP` takes 20 (staff
replies, resends included), `SUPPORT_PUBLIC_CONFIRMATION_DAILY_CAP` takes 15 (the public form's
confirmations), and about 65 are left for the password reset codes and the BDC alert (#737), less
the mail that the same account receives (see "Email answers to support replies"). The Railway
variables carry the same values as these defaults, so nothing differs between the code and a
deployment. Raise the caps together with the plan, never above its quota.

**The BDC's live chat alert (#737).** `BDC_ALERT_EMAIL` is the one mailbox told of each new live
chat request: exactly one plain ASCII address, as `SUPPORT_REPLY_TO` (anything else stops the api at
startup). Unset or empty, no email goes and the api logs `support_chat_alert_skipped` with the
chat's id. `BDC_ALERT_LOCALE` is the email's language, `en` (default) or `es`. The email is fixed
words, never the subject the pro typed, and goes once per chat: its Resend idempotency key is
`support-chat-requested:<chat id>`. A send that fails is logged (`support_chat_alert_unavailable`,
the chat's id) and the chat stands. It has no cap of its own: there is one alert per new chat, and a
pro has one requested or open chat at a time (the next only once the team closed the last), so a
pro's alerts are at most one more than the team's closes of their chats; a refused create sends
none. It shares the free Resend plan's 100 emails a day with the password reset codes, the public
form's confirmations (`SUPPORT_PUBLIC_CONFIRMATION_DAILY_CAP`) and the staff replies
(`SUPPORT_REPLY_DAILY_CAP`): what those two caps leave is what the reset codes and these alerts
share.

### worker

The worker builds the same settings when `app/worker.py` is imported, so the same validators
stop it: without every required variable it crash-loops under its `ALWAYS` restart policy and
never logs `worker_started`. Use the same values as api.

| Variable                           | Value                                                                                   | Secret          | Source      |
| ---------------------------------- | --------------------------------------------------------------------------------------- | --------------- | ----------- |
| `APP_ENV`                          | same as api; REQUIRED on Railway, or it refuses to start (#812)                         | no              | D3.1 (#22)  |
| `LOG_LEVEL`                        | same as api                                                                             | no              | D3.1 (#22)  |
| `DATABASE_URL`                     | `${{Postgres.DATABASE_URL}}`                                                            | yes (reference) | D3.1 (#22)  |
| `REDIS_URL`                        | `${{Redis.REDIS_URL}}`                                                                  | yes (reference) | D3.1 (#22)  |
| `SENTRY_DSN`                       | same as api                                                                             | no              | D3.1 (#22)  |
| `JWT_SECRET`                       | same as api                                                                             | yes             | D4.2 (#25)  |
| `RATE_LIMIT_KEY_SECRET`            | same as api                                                                             | yes             | #137        |
| `WEB_SERVICE_KEY`                  | same as api                                                                             | yes             | #409        |
| `REFRESH_ROTATION_SECRET`          | same as api                                                                             | yes             | #152        |
| `TWILIO_ACCOUNT_SID`               | same as api                                                                             | no              | D4.3 (#26)  |
| `TWILIO_AUTH_TOKEN`                | same as api                                                                             | yes             | D4.3 (#26)  |
| `TWILIO_VERIFY_SERVICE_SID`        | same as api                                                                             | no              | D4.3 (#26)  |
| `RESEND_API_KEY`                   | same as api                                                                             | yes             | D4.3 (#27)  |
| `EMAIL_FROM`                       | same as api                                                                             | no              | D4.3 (#27)  |
| `S3_ENDPOINT_URL`                  | same as api                                                                             | no              | D6.2 (#35)  |
| `S3_BUCKET`                        | same as api                                                                             | no              | D6.2 (#35)  |
| `S3_ACCESS_KEY_ID`                 | same as api                                                                             | yes             | D6.2 (#35)  |
| `S3_SECRET_ACCESS_KEY`             | same as api                                                                             | yes             | D6.2 (#35)  |
| `STRIPE_SECRET_KEY`                | same as api                                                                             | yes             | D7.1 (#39)  |
| `PUBLIC_API_URL`                   | same as api                                                                             | no              | D7.1 (#39)  |
| `EXPO_ACCESS_TOKEN`                | optional; set it only if Expo enhanced push security is on                              | yes             | D10.3 (#54) |
| `ORPHAN_UPLOAD_MIN_AGE_HOURS`      | same as api (shared variable)                                                           | no              | #191, #298  |
| `ORPHAN_UPLOAD_MODE`               | optional; `delete` by default (#529); in `dry_run`, it only counts and logs (see below) | no              | #191, #529  |
| `JOB_PHOTO_ATTACH_MAX_AGE_MINUTES` | same as api (shared variable)                                                           | no              | #298        |
| `GEOCODE_ON_SAVE`                  | same as api (shared variable); see "Geocode on save"                                    | no              | #384        |
| `LOCATION_REDIS_URL`               | same as api; without it no live update is sent (see "Live positions")                   | yes (reference) | #596        |
| `MAPBOX_ACCESS_TOKEN`              | same as api; for the live updates' ETA, and for `GEOCODE_ON_SAVE=true`                  | yes             | #384, #596  |
| `APNS_KEY_ID`                      | the APNs key's id (Apple developer account, Keys); worker only                          | no              | #597        |
| `APNS_TEAM_ID`                     | the Apple team's id; worker only                                                        | no              | #597        |
| `APNS_BUNDLE_ID`                   | `com.jackfixit.app`, the production build's; worker only (see "Live positions")         | no              | #597        |
| `APNS_PRIVATE_KEY`                 | the .p8 key's contents; worker only; never in chat, a PR or a log                       | yes             | #597        |
| `APNS_USE_SANDBOX`                 | optional, `false`; `true` only for builds signed for development (run from Xcode)       | no              | #597        |

`ORPHAN_UPLOAD_MIN_AGE_HOURS` and `JOB_PHOTO_ATTACH_MAX_AGE_MINUTES` must hold the same values
on api and worker: the api refuses job photo uploads older than the window, and the worker's
orphan sweep deletes only uploads older than the minimum age. Each service checks the rule
(window at most half the minimum age) against its own values only, so set both as shared
variables, or the sweep can delete a photo a job just attached (#298).

`ORPHAN_UPLOAD_MODE` is `delete` by default (#529; Cesar 2026-11-23): an upload no row
references is deleted once it is `ORPHAN_UPLOAD_MIN_AGE_HOURS` old (24). `dry_run` only counts
and logs (`orphan_uploads_swept`). The api bounds what one account can leave behind: 30 upload
URLs an hour (`UPLOAD_URL_LIMIT` per `UPLOAD_URL_WINDOW_SECONDS`), and at most
`UPLOAD_PENDING_MAX_BYTES` (200 MiB) of uploads nothing holds yet (413 past it). To check it,
the api lists the account's own files with short bounds of its own (`S3_REQUEST_*`: 2 s to
connect, 5 s to read, 2 attempts; at most `UPLOAD_PENDING_LIST_TIMEOUT_SECONDS`, 10 s, in
all); a storage or Redis that does not answer gives 503, never a URL. An upload begun before
its URL ends still counts for `UPLOAD_GRANT_GRACE_SECONDS` (1200) after it. A new request takes
media uploaded at most `JOB_PHOTO_ATTACH_MAX_AGE_MINUTES` (12 h) before, as job and dispute
photos do (else 422 `upload_expired`), so the sweep never deletes a file a request then
attaches. **Cesar (ops):**
a worker that has `ORPHAN_UPLOAD_MODE=dry_run` set by hand keeps it: delete the variable (or set
`delete`), staging first, then production.

The worker makes the profile photos' safe copies (#655, Cesar 2026-12-04): the other party of a
job is shown a profile photo only as its copy, under an opaque key with no user id, metadata
stripped. The `copy_profile_photos` cron, every `PROFILE_PHOTO_COPY_MINUTES` (5), adds the copy
of up to `PROFILE_PHOTO_COPY_BATCH_SIZE` (100) photos without one (the existing ones first: the
backfill) and deletes the copies of photos no longer shown, once each has been settled for
`MEDIA_SANITIZE_JOB_TIMEOUT_SECONDS` (a timed-out upload can land late); `apps/api/.env.example`
explains each setting. Until a photo's copy is ready, the other party sees no photo. The originals stay where
they are, and their owner still sees them (expand only). The backfill is complete when this
returns 0 (run it on staging, then production, before any contract step; a copy that failed,
a file that cannot be made safe, keeps it above 0 and shows as `safe_status = 'failed'`):

```sql
SELECT count(*) FROM (
  SELECT photo_key FROM users
  WHERE role = 'customer' AND status <> 'deleted' AND photo_key IS NOT NULL
  UNION ALL
  SELECT p.photo_key FROM pro_profiles p JOIN users u ON u.id = p.user_id
  WHERE u.status <> 'deleted' AND p.photo_key IS NOT NULL
) shown
WHERE NOT EXISTS (
  SELECT 1 FROM profile_photo_copies c
  WHERE c.file_key = shown.photo_key AND c.safe_status = 'ready'
);
```

The worker makes the transfers to the pros (D13.3, #68) with the same `STRIPE_SECRET_KEY` it
cancels unpaid payments with: a task queued when a job is confirmed, and the
`release_confirmed_jobs` cron for whatever is left, and the `check_transfer_reversals` cron
reads made transfers again for a reversal (read-only, on the same settings). Its optional settings have defaults
(`TRANSFER_RELEASE_SWEEP_MINUTES`, `TRANSFER_RELEASE_SWEEP_TIMEOUT_SECONDS`,
`TRANSFER_RELEASE_BATCH_SIZE`, `TRANSFER_STUCK_PENDING_MINUTES`; `apps/api/.env.example`
explains each). The Stripe webhook endpoint must also send `transfer.reversed`, beside the
`payment_intent.*` events: the API marks a reversed transfer for staff. An admin's dispute
resolution (#76) refunds through the API with the same key; `REFUND_STUCK_PENDING_MINUTES` is
optional too. The platform webhook endpoint must also send `refund.updated`, `refund.failed`
and `charge.refund.updated`: a dispute settles only once Stripe says its refund succeeded, and
the worker reads each refund event's refund from Stripe with the same key (#433). `REFUND_ABANDON_ENABLED` (api, default `false`) lets staff
abandon a dispute's refund Stripe refused for good (`scripts.resolve_dispute_refund`, #434):
turn it on only after the deploy that contains the abandoned-refund reader has finished on the
api AND the worker, so no previous release is serving; Cesar sets it when a repair is needed.
A customer's cancel (#69) keeps `CANCELLATION_FEE_BPS` (api, default 1500) of the job price once
the pro is on the way; the worker makes the cancelled job's refund with the same Stripe key, a
task per cancel and the `retry_cancel_refunds` cron for whatever is left
(`CANCEL_REFUND_SWEEP_MINUTES`, `CANCEL_REFUND_SWEEP_TIMEOUT_SECONDS`,
`CANCEL_REFUND_BATCH_SIZE`, all optional), and the same refund events settle it.

`apps/api/tests/test_railway_doc.py` fails when a setting that staging or production requires
is missing from either table, so this list cannot fall behind `app/config.py`.

### web

| Variable                        | Value                                                                                                                                                                                                                                                                                                               | Secret | Source          |
| ------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------ | --------------- |
| `APP_ENV`                       | `staging` or `production` (only production is indexable)                                                                                                                                                                                                                                                            | no     | D3.1 (#22)      |
| `API_INTERNAL_URL`              | `http://${{api.RAILWAY_PRIVATE_DOMAIN}}:${{api.PORT}}`                                                                                                                                                                                                                                                              | no     | D3.1 (#22)      |
| `REFRESH_TOKEN_TTL_SECONDS`     | the api's refresh token lifetime (2592000 unless the api sets another); the panel's session cookie lasts as long                                                                                                                                                                                                    | no     | D16.1 (#80)     |
| `API_TIMEOUT_MS`                | `5000`: the longest wait on the api for one call, body included                                                                                                                                                                                                                                                     | no     | D16.1 (#80)     |
| `SITE_URL`                      | optional: the site's public origin, e.g. `https://${{RAILWAY_PUBLIC_DOMAIN}}` or the custom domain                                                                                                                                                                                                                  | no     | D17 (#403)      |
| `BUSINESS_TIME_ZONE`            | optional, mirrors the api's `BUSINESS_TIME_ZONE` (unset: its default, `America/New_York`): the KPI page's presets end today there                                                                                                                                                                                   | no     | D16.5 (#84)     |
| `METRICS_MAX_RANGE_DAYS`        | optional, mirrors the api's `METRICS_MAX_RANGE_DAYS` (unset: its default, `366`): the longest range the KPI page asks for                                                                                                                                                                                           | no     | D16.5 (#84)     |
| `DISPUTE_AGE_WARN_HOURS`        | optional: the hours after which an open dispute's age turns amber in the panel (unset: `24`)                                                                                                                                                                                                                        | no     | #83             |
| `DISPUTE_AGE_LATE_HOURS`        | optional: the hours after which it turns red (unset: `48`; ignored with the amber one unless it is larger)                                                                                                                                                                                                          | no     | #83             |
| `HOME_REFRESH_SECONDS`          | optional: the seconds between two reads of the open home board in the panel while its tab is shown (unset: `10`; at most `2147483`, a larger value is cut to it)                                                                                                                                                    | no     | #778            |
| `HOME_REFRESH_MAX_SECONDS`      | optional: the seconds between two reads after one that failed or while the tab is hidden, never fewer than the first; also how long one read may take (unset: `60`; at most `2147483`, about 24.8 days, the longest wait a browser's timer holds: a larger value is cut to it)                                      | no     | #778            |
| `INTEREST_FORM_ENABLED`         | `true` shows the "tell me when the app is out" form on `/app` and `/es/app`; read when the site is built, so a change needs a deploy (unset: off)                                                                                                                                                                   | no     | #409            |
| `INTEREST_FORM_SECRET`          | required while the form is on: random, at least 32 characters; signs the form's token, never leaves the web server                                                                                                                                                                                                  | yes    | #409            |
| `INTEREST_FORM_MIN_SECONDS`     | optional: how old the form's token must be to send (unset: `3`)                                                                                                                                                                                                                                                     | no     | #409            |
| `INTEREST_FORM_MAX_AGE_SECONDS` | optional: how old it may be at most (unset: `7200`)                                                                                                                                                                                                                                                                 | no     | #409            |
| `WEB_SERVICE_KEY`               | required: the api's `WEB_SERVICE_KEY`, the same value; sent only from the web server to the api, by the interest form (needed at build while on), the request flow and support form (needed while on) and the panel's sign-in, refresh, sign-out and password change (unset: the api sees the panel as one address) | yes    | #409, #86, #530 |
| `CLIENT_IP_HEADER`              | `x-real-ip` on Railway (see below): the one edge header holding the visitor's address (its last value is forwarded; an `x-jfi-*` name is ignored; unset: no address is forwarded, and the panel's sign-ins share one limit)                                                                                         | no     | #409, #530      |
| `REQUEST_FLOW_ENABLED`          | `true` turns on the web request flow, `/request` and `/es/request` (unset: off, a 404, and its server actions do nothing)                                                                                                                                                                                           | no     | #86             |
| `REQUEST_FORM_SECRET`           | required while the flow is on: random, at least 32 characters; signs the request form's token, never leaves the web server                                                                                                                                                                                          | yes    | #86             |
| `REQUEST_FORM_MIN_SECONDS`      | optional: how old the request form's token must be to send (unset: `3`)                                                                                                                                                                                                                                             | no     | #86             |
| `REQUEST_FORM_MAX_AGE_SECONDS`  | optional: how old it may be at most (unset: `7200`)                                                                                                                                                                                                                                                                 | no     | #86             |
| `PHONE_COUNTRY_CODE`            | optional: the calling code the flow's phone numbers are sent with; one of the api's `PHONE_ALLOWED_COUNTRY_CODES` (unset: `+1`)                                                                                                                                                                                     | no     | #86             |
| `APP_STORE_URL`                 | optional, https: the app's App Store page for the request flow's "sent" screen; set it and `PLAY_STORE_URL` once the app is in the stores (unset: the screen links to `/app`)                                                                                                                                       | no     | #86             |
| `PLAY_STORE_URL`                | optional, https: the app's Google Play page, as `APP_STORE_URL`                                                                                                                                                                                                                                                     | no     | #86             |
| `SUPPORT_FORM_ENABLED`          | `true` turns on the support page and form, `/support` and `/es/support`, once the staging check of `CLIENT_IP_HEADER` passes; read when the site is built, so a change needs a deploy; needs `WEB_SERVICE_KEY` to send (unset: off, a 404, and its server action sends nothing)                                     | no     | #644            |
| `SUPPORT_REPLY_TO`              | the mailbox a person's answer to a staff reply reaches (the email's `Reply-To`; default `support@johngotit.com`); also `SUPPORT_REPLY_MAX_PER_TICKET` (20) and `SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF` (5) cap the replies, each one a real email on the shared Resend account                                        | no     | #775            |

`SUPPORT_REPLY_TO` (api, #818, #823) must be exactly ONE plain ASCII email address with a local part
of at most 64 characters: a list, a display name, a quoted part, whitespace, a line break or a
non-ASCII letter stops the api and the worker at startup (unset: the default applies).
`SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF` (api, 5 by default, #823, #829) is the most reply EMAILS one
staff member sends per rolling day, a first send and every resend alike (counted from the audit log),
and the api and the worker refuse to start when it is above `SUPPORT_REPLY_DAILY_CAP` (equal is accepted). Below the cap,
one member, or a stolen staff session, uses at most their own limit and the others keep the rest;
several members together can still reach the cap, which is what the cap is for. Raise both with the
paid Resend plan. `SUPPORT_REPLY_MAX_ATTEMPTS` (api, 3 by default, #829) is the most provider
attempts ONE reply gets, the first send included: past it a resend answers 409
`reply_attempt_limit` and the answer is a new reply. Four of these limits are set on Railway, on
api and worker, in production and in staging (Cesar, 2026-12-22): `SUPPORT_REPLY_DAILY_CAP=20`,
`SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF=5`, `SUPPORT_PUBLIC_CONFIRMATION_DAILY_CAP=15` and
`SUPPORT_PUBLIC_CONFIRMATION_HOURLY_CAP=5`, each equal to the code's default; a variable that is
not set uses its default. `SUPPORT_REPLY_DAILY_CAP` (api, 20 by default, #818) caps the reply EMAILS of all staff
together per rolling day: every new attempt that calls the provider (a first send, a resend, a
confirmed resend) takes a slot, counted from the append-only audit log, so deleting a reply or an
account gives none back; past it the api answers 429 `support_reply_daily_cap`. The free Resend plan
sends 100 a day, shared with the reset codes and the public form's confirmations: keep the cap well
under it, and raise it with the plan.

`SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS` (api, 300 by default, #775): a staff reply is stored
`sending` before its email goes, and stays so whenever the outcome is not known: a lost answer, a
timeout, an unreachable provider, a server error, a 409 idempotency answer (another request holds
the key, or it was used with another payload: the message may have gone out), or anything the api
does not recognise. Only a documented 4xx that proves the message was not accepted (a validation
error, a bad key, a quota, a rate limit: `RESEND_ERRORS` in `app/integrations/email.py`) makes it
`failed`, and staff may send a `failed` reply again at once (a new attempt, a new provider key).
The api **never sends a `sending` reply again by itself**: there is no automatic retry. Once a
reply has been `sending` for this many seconds it counts as `unconfirmed` (it may have been
delivered; nothing can tell), and the only way to send it again is a staff member's explicit
confirmation (`confirm_may_duplicate`), a new attempt with a new key that can reach the writer
twice. Two more settings make "older than the timeout" safe: a dispatch must start within
`SUPPORT_REPLY_DISPATCH_START_LIMIT_SECONDS` (30) of its request, by the api process's own clock,
or nothing is sent (the reply then becomes `unconfirmed` by itself), and the email call itself is
capped at four times `RESEND_TIMEOUT_SECONDS`; `SUPPORT_REPLY_DISPATCH_MARGIN_SECONDS` (60) is the
safety time on top, and the api refuses to start unless the sending timeout is more than the start
limit, that cap and the margin together (with the defaults 30 + 20 + 60 = 110 s against 300 s).

`CLIENT_IP_HEADER` must be `x-real-ip` on Railway. Railway's edge replaces any `X-Forwarded-For`
a client sends, but the number of its entries is not fixed, an entry after the first can come from
Railway itself, and Railway does not document or guarantee that header. With `x-forwarded-for`
(the web forwards its last value), six support sends from one machine within one UTC hour, each
with its own spoofed `X-Forwarded-For` and email, were all accepted: the limit did not hold per
real address (#644). On requests through the public domain, the edge sets `X-Real-IP` to the
visitor's address and overwrites any copy a client sends (services on the private network can
send any headers). That is what a Railway employee says on Railway's forum
([X-Real-IP and X-Forwarded-For behind the edge](https://station.railway.com/questions/security-clarification-x-real-ip-and-x-115c7e09)),
not a versioned guarantee: after Railway changes its edge, check again on staging. With N the
api's `SUPPORT_PUBLIC_TICKET_LIMIT` (5 by default), send the support form N + 1 times from one
machine within one UTC hour. Give every send its own spoofed `X-Real-IP` and `X-Forwarded-For`
values AND a fresh email no other send uses (for example `delivered+1@resend.dev` up to
`delivered+6@resend.dev` with the default limit): the api also limits each email, so a reused
email gets the last send refused even when the address is wrong. The first N must be sent and the
last refused (`rate_limited`). Then one send from another network, such as a phone on mobile data,
must be sent: if it is refused, every visitor shares one address.

### The api's client address (#762)

The api's per-IP limits (sign-in, registration, refresh, the public forms the web forwards) key
on the caller's address. For the mobile app, which calls the api's public domain directly, that
address must be the visitor's own, not Railway's edge. Railway's edge rebuilds `X-Forwarded-For`
(its entry count and order are unsupported and not guaranteed), so on Railway the api reads `X-Real-IP` instead, the
same header and the same reason as the web's `CLIENT_IP_HEADER` above. Set `CLIENT_IP_HEADER=x-real-ip`
on the api service, with `FORWARDED_ALLOW_IPS` the edge's range (`100.64.0.0/10`).

The trust model (`app/client_ip.py`):

- `FORWARDED_ALLOW_IPS` is a **deployment assumption, not proof of the edge's identity**: the api
  cannot tell that a peer in the list is Railway's edge, only that you said so. The header counts
  only when the TCP peer is in that list. A caller outside the list keeps its own socket address
  and a header it sends is ignored, so a forged `X-Real-IP` from such a caller cannot choose a
  limit bucket. That includes a service on `railway.internal`, but only for as long as its
  addresses stay outside the list: Railway publishes no range for them (environments created after
  2025-10-16 also have IPv4 addresses there), so if they fell inside `100.64.0.0/10` those services
  would be trusted. That is the same set uvicorn already trusts for `X-Forwarded-For` today, so it
  is not new, and the staging step below checks it.
- The edge overwrites `X-Real-IP` with the address it saw, so a visitor cannot choose it either. A
  Railway employee says so on the forum (link above); it is not a versioned guarantee. The order
  and count of `X-Forwarded-For` entries are unsupported and not guaranteed by Railway, which is
  why the api does not use it here.
- The header's last value counts; a value that is not an address, or a missing header, leaves the
  socket address. IPv6 and IPv4-mapped forms are one address (`::ffff:1.2.3.4` is `1.2.3.4`).
  A per-IP limit counts an IPv6 client by its **/64** (`2001:db8:1:2::/64`), so one client with a
  /64 cannot take a new bucket per address (#817); an IPv4 client is counted by its address.
- A caller that really connects from inside `FORWARDED_ALLOW_IPS` can name any address in the
  header. Keep the list to the edge's range: with the header set, the api refuses to start when
  the list trusts everyone (`*`, `0.0.0.0/0`, `::/0`, or networks that together cover a whole
  family, such as `0.0.0.0/1,128.0.0.0/1` or `::/1,8000::/1`: they are collapsed first, #817; space no peer connects from, `224.0.0.0/3`, `::ffff:0:0/96` and `ff00::/8`, counts as covered, so a list that skips only that is refused too, #822), because a direct caller would then never be
  limited and could fill a visitor's bucket. That applies in staging and production **and on any
  Railway deployment whatever `APP_ENV` says**: Railway sets `RAILWAY_ENVIRONMENT_NAME`,
  `RAILWAY_ENVIRONMENT_ID`, `RAILWAY_PROJECT_ID`, `RAILWAY_SERVICE_ID` and `RAILWAY_DEPLOYMENT_ID`
  on every deployment ("Railway-provided variables", docs.railway.com/reference/variables; the
  page does not say "runtime" in so many words, so this is the one thing to confirm on staging),
  and any one of them non-empty counts. `APP_ENV` is one of `development`, `test`, `staging`,
  `production`: a misspelling is a startup error (never `development`), and so is an ABSENT one on
  a Railway deployment (#812: the api, the worker, alembic and every script refuse to start with
  "APP_ENV must be set on a Railway deployment"; elsewhere an absent one is still `development`,
  for a developer's machine and CI). An EXPLICIT `development` or `test` on a Railway deployment
  is refused as well (#824, "APP_ENV must be staging or production on a Railway deployment"):
  both skip every staging/production check and run the webhooks in non-live mode. The only way
  around it is `ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY=true`, for a scratch environment on purpose
  (unset on every service; never set it on staging or production). Set `APP_ENV` on every Railway
  service, the worker and the pre-deploy command included. Only a machine with none of the
  Railway variables (`RAILWAY_TOKEN`, a CLI credential, is not one) and `APP_ENV` development or
  test may trust everyone. A Railway deployment runs as development or test only with the
  explicit opt-in `ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY=true` (#830), a scratch environment on
  purpose; without it the api refuses to start.
- It fails to one shared bucket, quietly, in two ways, so the api logs a WARNING for each (at most
  once per `CLIENT_IP_WARN_INTERVAL_SECONDS`, 60 by default, never with an address, never for a
  health check): `client_ip_header_missing_from_trusted_peer` (the header is missing or is not an
  address: a typo such as `x-real-ip2`, or an edge that stopped setting it) and
  `client_ip_header_from_untrusted_peer` (a peer that is not in the list sent the header: the
  proxy's address is not in `FORWARDED_ALLOW_IPS`, the default `127.0.0.1` for one). Look for them
  in `railway logs` after switching it on.
- An IPv6 zone id (`fe80::1%eth0`) is dropped from an address; limits key per address, so an IPv6
  visitor with a whole `/64` has many keys (as before).
- Unset, nothing changes: uvicorn reads `X-Forwarded-For` for the peers in `FORWARDED_ALLOW_IPS`.
  Set, uvicorn's own reading is turned off, so a rebuilt `X-Forwarded-For` is never used.

Verify on staging after setting it, and again after Railway changes its edge. Each real source
address must get its own limit: from two networks (a phone on mobile data, and this machine) send
a harmless public route that writes nothing and has a small limit: `POST /v1/waitlist` with an
unknown `category_id` (`422 invalid_category` while allowed, `429` once the per-address limit
`WAITLIST_JOIN_LIMIT`, 5 by default, is spent). Give every call its own email: the contact has
a limit of its own. From one network send it N + 1 times, each time with a different spoofed
`X-Real-IP` and `X-Forwarded-For`: the last must be `429` (forgery does not help). Then one call
from the other network must be `422`, not `429` (the limit is per visitor, not one shared edge
address). `railway logs --http` (the api service) shows
the `srcIp` of every request: compare it with the address each network really has.

One more check, for the private network, which classifies the internal callers (deployment
validation pending: nothing here is proven until it has been run on staging). From inside the
project (for example a shell on the web service, or `railway ssh`), `curl -4` and `curl -6` to
`api.railway.internal` (the api's port) `/v1/waitlist` N + 1 times, with a **different** spoofed
`X-Real-IP` value on every call and a fresh email on every call. Read the result like this:

- A `429` by the (N + 1)th call: the header is **ignored**. All the calls shared the socket
  peer's bucket, so internal callers are outside `FORWARDED_ALLOW_IPS`. Good: this is what we want.
- No `429` at all: each call landed in its own bucket because the header was **trusted**, so the
  internal caller is inside `FORWARDED_ALLOW_IPS` and can choose its own bucket. Do not switch
  the header on; narrow the list first.

The same spoofed value on every call would not tell these apart (the last call is `429` either
way), which is why the value must vary.

The web server calls the API over the private network; browsers and the mobile app use the
api's public domain. `SITE_URL` is read when the site is built: it gives the showcase page
(`/app`, `/es/app`) its canonical, `hreflang` and Open Graph addresses, and without it the
page carries none of them.

## Deploys

- Connect the GitHub repo to each of api, worker and web. Staging tracks `develop`, production
  tracks `main`.
- Enable **Wait for CI** on every service in both environments. Railway then waits for the
  GitHub Actions `CI` workflow on the pushed commit and skips the deploy when it fails, so a red
  commit never reaches an environment. CI runs on pushes to `develop` and `main` for this.
- Before the merge that takes #724 (the panel's routes ask for the agents' permissions) to an
  environment's branch, list that environment's agents with no permission stored: the merge
  deploys by itself once CI is green, and from that deploy on the API refuses them nearly the
  whole panel (403 `permission_required`). An agent made while #723's release was going out
  can be one. This only reads, and can run in any SQL console of the environment's Postgres:

  ```sql
  SELECT u.id, u.status, u.created_at::date AS made,
         EXISTS (SELECT 1 FROM audit_log a
                 WHERE a.entity_type = 'user' AND a.entity_id = u.id
                   AND a.action = 'staff.set_permission') AS turned_off_by_an_admin
  FROM users u
  WHERE u.role = 'agent' AND u.status IN ('active', 'suspended')
    AND NOT EXISTS (SELECT 1 FROM staff_permissions p WHERE p.user_id = u.id)
  ORDER BY u.created_at;
  ```

  No row: merge. A row with `turned_off_by_an_admin` true is on purpose: leave it. For each
  other row, an admin gives that agent the permissions a new one starts with:
  `python -m scripts.agent_permissions grant --agent <user id> --operator <admin email>`
  asks to confirm, is audited and changes nothing the second time.
  `python -m scripts.agent_permissions check` lists the same agents and only reads.

  The script ships with that deploy, so the running image does not have it. Before the
  merge, run it from a checkout of the branch to merge (`apps/api`, with `uv run`), in a
  terminal with the api service's variables and a `DATABASE_URL` that reaches that
  environment's Postgres from outside Railway; the first line of `check` is the database it
  read. Or right after the deploy, from a shell in the service (`railway ssh --service api`):
  until then those agents are refused; admins never are.

  Where the query fails because `staff_permissions` does not exist, no build with #723 has
  run yet: that same deploy creates the table and gives the permissions to the agents of that
  moment. Run `check` right after it.

- **A new version of a legal document** (#967 took the three to v3). The api's constants and the
  site's texts go out in one merge, and the api and the web deploy on their own, in no set order.
  No page fails meanwhile, but until both are live one of two things happens. The api first: the
  app asks accounts to accept a version whose page still shows the text before it. The web first:
  the site shows the new text while the api still records the version before it.

  In production, pin the api so that only the second can happen, and for as short as you make it:
  1. Before the release, set `TERMS_VERSION`, `PRIVACY_VERSION` and `PRO_AGREEMENT_VERSION` on
     the **api** to the ids in force until then. They replace the constants; the worker reads
     none of them.
  2. Release, and wait for the web's deploy.
  3. Open the three pages (`/terms`, `/privacy`, `/pro-agreement`): each one shows its new id
     under the title. All three, before the next step.
  4. Remove the three variables in one change. The api deploys again.
  5. When that deploy is live, confirm that the api serves the new ids: an account that opens
     the app is asked to accept, and `GET /v1/me/terms` with its token lists them.

  The pins do not close everything. From the moment the site shows the new texts until step 5,
  a person who signs up reads the new text, and the api records the version before it. Nothing
  looks wrong to them. After step 5 they are asked once more, as every account is, and that
  acceptance is recorded under the new version. This lasts as long as steps 3 and 4 take, plus
  one deploy of the api: minutes, so do them without a pause. The pins choose this case over the
  other on purpose: nobody is ever asked to accept a text that the site does not show yet. And
  with the pins left in place, the new version is never asked.

  From step 5 on, every customer and pro is asked once, at the app's next start or token
  refresh, to accept again before any screen opens; nobody is asked on the web, and staff accept
  nothing. The app opens the production site for the texts in every build, so on staging the api
  asks for the new version from the merge to `develop` on, while the page shows the one in
  production.

- Rollback: redeploy a previous deployment from the service's history. In production only a
  human does this.
- Rolling the api back to a build with #723 and without #724 is safe for the permissions (one
  older than #877 has the next point to look at): that build does not ask for them, so every
  agent may again call every route their role allows, as before. The stored permissions stay,
  and are in force again once a build with #724 serves. A build older than #723 stores none
  for the agents made while it serves: after one, run `check` before a build with #724 serves
  again.
- Do not roll the api back to a build older than PR #877 while any agent has a temporary
  password: `SELECT id, status FROM users WHERE must_change_password` lists them. The older build
  ignores the flag and the expiry, so that password, even an expired one, signs in with no forced
  change; and a new password that build writes leaves the flag on the row. If the rollback cannot
  wait, deactivate those agents first and leave them deactivated until a build with #885 serves
  again: its reactivation takes a new temporary password for each one.
- An api build without #885 turns an agent's account on with the password it had: while one
  serves, reactivate nobody. The panel's Reactivate and that route changed together. With only one
  of api and web on a build without #885, every reactivation is a 422 ("One of these fields wasn't
  accepted") that changes nothing: bring both to the same side.
- Do not roll the api back to a build older than PR #914 once an app that sends the platform fee
  with each quote (`fee_rate_bps`, #884) is out: the older build refuses the field, so every quote
  from that app gets a 422, which the app shows as a price or a duration above the allowed most.
- Do not roll the api back to a build older than PR #898 once `SUPPORT_INBOUND_ENABLED` has been on.
  An account deleted while the older build serves keeps the answers the person sent by email, their
  address included, and the ticket's reply token: that build knows neither, and nothing removes them
  later. If the rollback cannot wait, run this once a build with #898 serves again. It removes them
  for the deleted accounts and touches nothing else:

  ```sql
  DELETE FROM support_ticket_inbound_messages m USING support_tickets t, users u
    WHERE m.ticket_id = t.id AND t.user_id = u.id AND u.status = 'deleted';
  UPDATE support_tickets t SET reply_token = NULL FROM users u
    WHERE t.user_id = u.id AND u.status = 'deleted' AND t.reply_token IS NOT NULL;
  ```

  Then look at the webhook in Resend: the older build answers it with a 404, so Resend may have
  turned it off. Enable it, and replay what it missed.

## Health signals

What Sentinel checks after each deploy:

| Service | Signal                                                                      |
| ------- | --------------------------------------------------------------------------- |
| api     | `GET /health` 200 (liveness) and `GET /health/ready` 200 (Postgres + Redis) |
| worker  | a JSON log line with `"message": "worker_started"`                          |
| web     | `GET /api/health` 200                                                       |

### Verify Sentry (#397)

To prove that a service reports errors to Sentry, open a shell in it (`railway ssh` into api
or worker) and run `python -m scripts.sentry_smoke`. It is safe in any environment: it starts
Sentry as the service does, sends one synthetic event and touches nothing else (no database,
no request, no user). There is no HTTP route for it.

- It prints one line: the event id, the environment and the DSN's ingest host, never the DSN
  or its key. It waits 10 seconds at the most and nothing else after it.
- Exit 0: Sentry accepted the event (it answered 2xx). 1: `SENTRY_DSN` is not set (nothing
  sent). 2: not delivered: Sentry could not be reached, or refused the event (a wrong key or
  project in `SENTRY_DSN`, a rate limit, an error of its own; the line names the SDK's reason,
  such as `network`, `status_403`, `status_429`), or did not answer within the 10 seconds.
- In Sentry (project jackfixit-api) the issue is titled
  `RuntimeError: sentry smoke test (safe to resolve)`, tagged `smoke=true`, in the environment
  named by `APP_ENV`, with a stack trace through `scripts/sentry_smoke.py`, no local variable
  values and no host name. Exit 0 without that issue is a question about the project or its
  filters (the DSN of another project, an inbound filter), not a delivery failure.
- Cesar resolves or ignores the issue afterwards.

## Sentinel allowlist

`docs/agents/sentinel.md` is authoritative. Where each allowed change lives:

| Allowed change (staging only)                 | Where                                                |
| --------------------------------------------- | ---------------------------------------------------- |
| Build command, start command, watch paths     | `railway*.json` in the repo, or the service settings |
| Healthcheck path and timeout, restart policy  | `railway*.json` in the repo, or the service settings |
| Root directory, config file path, port        | Service settings                                     |
| Redeploy or restart a service                 | Service deployments                                  |
| Non-secret variables listed in `.env.example` | Service variables                                    |
| Service reference variables (`${{...}}`)      | Service variables                                    |

A fix that belongs in a config file is also proposed as a PR, so the repo and Railway agree.
Everything else (secrets, databases, domains, deletions, billing, members, any production
change) is a human's job.

## Backups and restore drill

Enable scheduled backups and point-in-time recovery (PITR) on the Postgres service in both
environments.

Restore drill (human only; first run for D3.1, #23, then before launch):

1. In staging, write down a marker: `alembic current` and the row count of a few tables.
2. Restore a recent backup, or a PITR timestamp, into a **separate** environment or a scratch
   Postgres service. Never restore over production.
3. Point a one-off connection at the restored database and compare the marker.
4. Record the date, the backup or timestamp used, how long it took and the result in the
   runbook (#101).
5. Remove the scratch database.

Confirm the exact dashboard steps on the first drill and update this section.

## First-time setup (human)

1. Create the project and the `staging` and `production` environments.
2. Add Postgres and Redis to each environment; enable backups and PITR. Add a second
   Redis, `redis-location`, with no volume and no backups ("Live positions" above).
3. Create api, worker and web from the GitHub repo with the root directories and config file
   paths above.
4. Set the variables above, then enable Wait for CI.
5. Generate public domains for api and web in staging; keep production private until D20.
6. For Sentinel: a project token scoped to the staging environment, and a GitHub token limited
   to issues and pull requests.
7. After the first deploy of each environment, create the first admin from a shell on the api
   service: `python -m scripts.create_staff_user` (it asks for the email and the role,
   and the password twice without echoing it). Public registration never creates staff
   accounts (#155). For a scripted setup: `--email … --role admin --password-env NAME`, with
   the password only in that environment variable.
8. The launch data seeds itself: the api's pre-deploy command (see Services) runs
   `python -m scripts.seed_categories` and `python -m scripts.seed_service_areas` after the
   migrations on every deploy, so a changed seed file lands with the deploy that ships it.
   Running them every time is safe, because they insert what is missing and never update or
   delete a row. The trade-off: a category deleted from the database comes back on the next
   deploy. That holds until the admin manages categories (#41); remove the seeds from the
   pre-deploy command then. Without the service areas, every request is refused
   with `zip_not_served`. The areas are South Florida with Broward active (#9). The sources and
   the rebuild steps are in `apps/api/app/modules/service_areas/SOURCES.md`.
   - **Switching a county on later** (Miami-Dade or Palm Beach): use the admin (#41), or run
     SQL. Example: `UPDATE service_areas SET active = true WHERE zip_code IN (...)` with that
     county's ZIPs from `seed_data.json`. Editing `active` in the file does nothing to rows that
     already exist.
