# Glossary

Jack Fix It's domain language. Code, issues and UI copy use the English terms; the context doc
and the plan are in Portuguese, so the Portuguese word follows in parentheses where it differs.

## Customer-visible statuses

What the customer sees for a request or job. The label is the English UI copy; the key is the
i18n key apps use. Keys enter the locale files (EN and ES) with the first screen that shows a
status (D8.5, #47).

| Status                   | i18n key                                | Shown when                                          |
| ------------------------ | --------------------------------------- | --------------------------------------------------- |
| Request Received         | `customerStatus.requestReceived`        | The request was created.                            |
| Reviewing                | `customerStatus.reviewing`              | The BDC is classifying it or asking for more info.  |
| Finding a Pro            | `customerStatus.findingAPro`            | The request was sent to pros.                       |
| Quote Ready              | `customerStatus.quoteReady`             | There is a quote to approve.                        |
| Scheduled                | `customerStatus.scheduled`              | Paid, with a date set.                              |
| Professional On The Way  | `customerStatus.professionalOnTheWay`   | The pro marked "on the way".                        |
| In Progress              | `customerStatus.inProgress`             | The pro checked in.                                 |
| Waiting for Confirmation | `customerStatus.waitingForConfirmation` | The pro completed the job; the 48 h window is open. |
| Completed                | `customerStatus.completed`              | Confirmed and paid out to the pro.                  |
| Needs Attention          | `customerStatus.needsAttention`         | A problem is open or the customer must act.         |
| Cancelled                | `customerStatus.cancelled`              | Cancelled by either side.                           |

## Internal job states

The values stored in the `status` columns (#108). Decided 2026-10-21 by Cesar; derived from the
plan's job-state diagram (plan p. 12) and the customer-visible statuses above. Code never sets a
status directly: the backend state machine (D12.1, #60) changes them and writes `job_events`.

**Request** (`service_requests.status`)

| State         | Meaning                                                                  |
| ------------- | ------------------------------------------------------------------------ |
| `received`    | Created from the app, the web or by phone; nobody has handled it yet.    |
| `reviewing`   | The BDC is classifying it or asking for more information.                |
| `finding_pro` | Sent to pros; waiting for quotes.                                        |
| `quote_ready` | At least one quote waits for the customer's decision.                    |
| `accepted`    | The customer accepted a quote; the job is created when payment succeeds. |
| `expired`     | Closed without an accepted quote because it ran out of time.             |
| `cancelled`   | Cancelled by either side before a job exists.                            |

Request transitions and who may make each one live in
`apps/api/app/modules/requests/transitions.py` (D12.1, #160): `RequestStateMachine` applies them
and answers 409 `invalid_transition` otherwise. The terminal states are `expired` and
`cancelled`. Cesar approved four more edges on 2026-10-22:

- `quote_ready → finding_pro` (system): every quote was withdrawn or expired before the
  request's own deadline, so the request goes back out.
- `accepted → quote_ready` (system): the payment failed (#61); the customer can retry or pick
  another quote.
- `accepted → cancelled` (the customer who owns it, or staff; the system after the pro cancels
  the paid job, #69): abandoned before paying, no money has moved; or its paid job was cancelled
  by either side (#69), the job's cancellation holding the refund. Never reopened: the
  customer's way back is a new request.
- `finding_pro → reviewing` (staff): the BDC pulls the request back to reclassify it.

What the customer sees for a request, decided 2026-10-21 by Cesar. The mapping lives in
`apps/api/app/modules/requests/customer_status.py` and the API returns it as `customer_status`.
Once the request is paid, the job's status takes over (see the job mapping below).

| Request state | Customer sees                    |
| ------------- | -------------------------------- |
| `received`    | `customerStatus.requestReceived` |
| `reviewing`   | `customerStatus.reviewing`       |
| `finding_pro` | `customerStatus.findingAPro`     |
| `quote_ready` | `customerStatus.quoteReady`      |
| `accepted`    | `customerStatus.quoteReady`      |
| `expired`     | `customerStatus.cancelled`       |
| `cancelled`   | `customerStatus.cancelled`       |

`accepted` keeps the quote screen while the payment is pending. A payment still unpaid
`PAYMENT_UNPAID_CANCEL_AFTER_SECONDS` after it was created (2 h by default, #297) is canceled:
the quote reopens (pending, or expired past its `expires_at`) and the request goes back to
`quote_ready`, or `finding_pro` with no live quote left, so another quote can be accepted.

**Quote** (`quotes.status`)

| State       | Meaning                                          |
| ----------- | ------------------------------------------------ |
| `pending`   | Sent to the customer, who has not decided yet.   |
| `accepted`  | The customer accepted it; payment follows.       |
| `rejected`  | The customer declined it.                        |
| `expired`   | Past its `expires_at`, or its request cancelled. |
| `withdrawn` | The pro withdrew it before the customer decided. |

**Job** (`jobs.status`). A job is created when the payment succeeds (`payment_intent.succeeded`),
so there is no unpaid state.

| State         | Meaning                                                                          |
| ------------- | -------------------------------------------------------------------------------- |
| `scheduled`   | Paid and held, with a date set.                                                  |
| `on_the_way`  | The pro marked "on the way".                                                     |
| `in_progress` | The pro checked in (check-in and photos).                                        |
| `completed`   | Done by the pro (after photos); the customer's 48 h confirmation window is open. |
| `confirmed`   | Confirmed by the customer, or automatically after 48 h; the transfer is pending. |
| `paid_out`    | The transfer to the pro was created, after a full or partial release.            |
| `disputed`    | The customer opened a problem; the transfer is blocked until an admin decides.   |
| `refunded`    | Fully refunded after an admin decision.                                          |
| `cancelled`   | Cancelled by either side.                                                        |

Job transitions, who may make each one, and the customer-visible mapping live in
`apps/api/app/modules/jobs/transitions.py` (D12.1, #60): `JobStateMachine` applies them, writes
a `job_events` row for every change and answers 409 `invalid_transition` otherwise. The
terminal states are `paid_out`, `refunded` and `cancelled`.

| Job state               | Customer sees                           |
| ----------------------- | --------------------------------------- |
| `scheduled`             | `customerStatus.scheduled`              |
| `on_the_way`            | `customerStatus.professionalOnTheWay`   |
| `in_progress`           | `customerStatus.inProgress`             |
| `completed`             | `customerStatus.waitingForConfirmation` |
| `confirmed`, `paid_out` | `customerStatus.completed`              |
| `disputed`              | `customerStatus.needsAttention`         |
| `refunded`, `cancelled` | `customerStatus.cancelled`              |

`refunded` shows as Cancelled: decided 2026-10-21 by Cesar.

## Support chat states

The values stored in `support_chats.status` (live chat, #732). Decided 2026-12-17 by Cesar.

| State       | Meaning                                                                   |
| ----------- | ------------------------------------------------------------------------- |
| `requested` | The pro asked, and nobody on the team has accepted yet. The pro waits.    |
| `open`      | An agent accepted it with the first message. Both sides write.            |
| `closed`    | The team closed it, or the pro's account was deleted. Read-only for good. |

The labels the pro sees, `supportChat.status.requested` ("Waiting for the team"),
`supportChat.status.open` ("Open") and `supportChat.status.closed` ("Closed"), enter the
locale files with the first screen that shows them (live chat piece 9).

## Roles

**customer**: a person who requests a service.

**pro**: a professional who quotes and performs services. Only approved pros with an active
Stripe account (`payouts_enabled`) receive requests.

**agent**: a BDC team member. Uses the admin/BDC panel only. What an agent may do is a set of
permissions an admin turns on or off one by one (`approve_pros`, `review_documents`,
`resolve_disputes`, `financial_actions`, `edit_pro_fee`, `manage_requests`, `support_chat`); an admin
always has all of them.

**admin**: approves pros, resolves disputes and takes financial actions. Uses the panel only.

## Terms

**BDC**: the support team that answers new requests in under 5 minutes, qualifies them,
matches pros by hand when needed and follows each job to the end.

**Request** (pedido): what the customer opens: what happened, photos or video, optional
category, location and date. It is also the BDC queue item. Identified to people by its public
code, e.g. `JF-000124`.

**Preferred period**: when in the request's preferred date the customer would like the visit:
`morning`, `afternoon`, `evening` or `flexible` (the default). Without a date the customer is
flexible and no period is stored. Pros propose the exact start in their quote.

**Dispatch**: sending a request to up to N eligible pros of its category and ZIP.

**Quote** (orçamento): a pro's fixed price for a request, with what is included, duration and
proposed date. Expires after a configurable time.

**Job**: an accepted and paid quote. Its amounts are frozen at payment.

**Confirmation window**: the 48 h after the pro completes a job, during which the customer
confirms or reports a problem; with no action, the job is confirmed automatically. Its length is
`JOB_AUTO_CONFIRM_AFTER_HOURS`; the customer's job view shows its end as `confirm_by` (#66,
#67). A job with a problem open (disputed) is never confirmed automatically.

**Dispute** (disputa): a problem the customer opens on a job. It blocks the transfer until an
admin releases it or refunds partially or fully.

**Transfer** (repasse): the payment from the platform balance to the pro's Stripe Express
account: job amount minus the take rate.

**Payout**: Stripe's automatic move of the pro's Express balance to their bank, on Stripe's
default schedule. There is no withdraw button, and the app never stores bank details.

**Live chat** (support chat): a pro's conversation with the BDC, opened with a subject, one
active at a time. Its states are under "Support chat states".

**Temporary password** (senha temporária): the password an admin types when creating a BDC
agent in the panel, when setting a new one for an agent (#856), or when reactivating one (#885:
the password the account had stops working). Nothing is emailed: the admin
hands it over. It signs the agent in for 7 days, and until the agent chooses their own password
the account can do nothing else in the panel. The team list shows each account's password
state: `temporary`, `temporary_expired` (set a new one) or `own`. The agent's login has to be a
real mailbox, theirs or the company's: once they have their own password, "forgot password"
sends its code there, so whoever reads that mailbox can take the account.

**Address book** (caderno de endereços): a customer's saved addresses, up to 4, each with a
name ("Home", "Work"). Separate from the address a request stores.

**Take rate**: the platform's percentage of each completed job. It is per pro and fixed on the
quote when the quote is created (#611); the payment uses the quote's rate. While the fee tiers'
switch is off, every pro without a fee override pays the flat `platform_take_rate_bps`. An app that
sends the rate it showed the pro has the quote refused when the rate changed meanwhile, so the pro
reviews the new one first (409 `fee_rate_changed`, #884).

**Fee override**: a platform fee set for one pro by staff (#715); it comes before the tier and the
default, and applies to quotes created after the change. Staff set, change or clear it with a
reason, and each change is audited (#716): an agent within 5% to 15%, an admin within 0% to 25%.

**Fee tier**: a lower take rate a pro earns from their completed jobs and ratings of the last 12
months (#611, decided 2026-12-17: base 15%, down to a 5% floor). Stored per pro and month in
`pro_fee_tiers`; it applies only when the switch `platform_fee_tiers_enabled` is on.

**Service area**: a region → city → ZIP entry stored in the database; it decides where requests
are accepted and which pros are eligible.

**Warranty window**: internal name for the period in which a customer can report a problem.
Length and wording pending (#4); never used in customer-facing copy.

**GMV**: gross merchandise value, the total amount transacted.

**PITR**: point-in-time recovery of the Postgres database.
