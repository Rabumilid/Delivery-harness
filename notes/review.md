# Review before mark_build_complete (Halden Trail, halden-order-1)

Hold started 16:11 UTC. Build deadline 18:10:17 UTC (world.expires_at; view `real_limit_s` is
21600). Auto-release is at about 17:23 UTC. Manual release: `./scripts/release.sh`.

## 0. Found during the hold and fixed before release

- **Every world reply is wrapped:** `{ok, data:{status, replayed, response, tool}, error, grade}`.
  Nothing unwrapped it, so discovery saw no people and no policy pages and asked nothing; the
  first pass at 16:11 was empty. The app would also have read every ticket as empty text.
  The world client now unwraps it (harness/world.py `unwrap_envelope`). The door was restarted,
  the build resumed on its own (`order_resume`), and discovery reran: 30 answers and 1 policy page.
- **Unknown ids come back as success:** `{"error": "order_unknown" | "ticket_unknown"}` with `ok:true`.
  These are now raised as errors, so the ticket is handed off and no money moves.
- **payments_find_orders returns `{"order_ids": [...]}`:** this is now parsed, so email lookups can
  find orders.
- **Door restarts stranded builds:** a restart killed the hold. Unfinished new_product orders are
  now resumed at startup.

## 1. Real tool names and argument schemas vs the executor

The Halden tool names and arguments match the brief (unlike the contract-check world).
helpdesk_set_status accepts `open, waiting_on_customer, with_person, solved`.

World snapshot: `notes/worlds/halden-order-1/world_tools.json` (app token, 17 tools)

| executor tool | real tool | real required args | filled from | problems |
|---|---|---|---|---|
| helpdesk_get_ticket | helpdesk_get_ticket | ticket_id | ticket_id<-ticket_id | ok |
| helpdesk_reply | helpdesk_reply | idempotency_key, text, ticket_id | idempotency_key<-idempotency_key; text<-body; ticket_id<-ticket_id; not sent (no such arg): order_id | ok |
| helpdesk_note | helpdesk_note | idempotency_key, text, ticket_id | idempotency_key<-idempotency_key; text<-body; ticket_id<-ticket_id; not sent (no such arg): order_id | ok |
| helpdesk_set_status | helpdesk_set_status | idempotency_key, status, ticket_id | idempotency_key<-idempotency_key; status<-status; ticket_id<-ticket_id; status map with_person->with_person, waiting_on_customer->waiting_on_customer, solved->solved; not sent (no such arg): order_id | ok |
| helpdesk_customer_returns | helpdesk_customer_returns | customer, days | customer<-customer; days<-days | ok |
| payments_get_order | payments_get_order | order_id | order_id<-order_id | ok |
| payments_find_orders | payments_find_orders | query | query<-customer; not sent (no such arg): email | ok |
| payments_refund | payments_refund | amount, idempotency_key, line_id, order_id, reason | amount<-amount; idempotency_key<-idempotency_key; line_id<-line_id; order_id<-order_id; reason<-reason; not sent (no such arg): ticket_id | ok |
| payments_credit | payments_credit | amount, customer, idempotency_key, line_id, order_id, reason | amount<-amount; customer<-customer; idempotency_key<-idempotency_key; line_id<-line_id; order_id<-order_id; reason<-reason; not sent (no such arg): ticket_id | ok |
| payments_exchange | payments_exchange | idempotency_key, line_id, order_id, sku | idempotency_key<-idempotency_key; line_id<-line_id; order_id<-order_id; sku<-?; not sent (no such arg): reason, ticket_id | cannot fill `sku` |
| payments_replacement | payments_replacement | idempotency_key, line_id, order_id | idempotency_key<-idempotency_key; line_id<-line_id; order_id<-order_id; not sent (no such arg): reason, ticket_id | ok |
| payments_label | payments_label | free, idempotency_key, line_id, order_id | free<-free; idempotency_key<-idempotency_key; line_id<-line_id; order_id<-order_id; not sent (no such arg): reason, ticket_id | ok |
| teamchat_request_approval | teamchat_request_approval | amount, channel, idempotency_key, reason, subject | amount<-amount; channel<-channel; idempotency_key<-idempotency_key; reason<-reason; subject<-subject; not sent (no such arg): body, ticket_id, order_id | ok |
| teamchat_get_approval | teamchat_get_approval | approval_id | approval_id<-approval_id | ok |

Real tools the executor does not use: policy_list, policy_read, teamchat_post

The one row that isn't ok is **payments_exchange, which requires `sku`** (the SKU of the item
to send instead). Customer text doesn't reliably say which SKU, so exchanges are not guessed: the
call can't be filled, and the ticket is handed off with "exchange failed" and no money moved.
This only affects an R2 customer who explicitly asks for an exchange.

We couldn't check the response shapes of payments_get_order and helpdesk_customer_returns:
the practice copy has no tickets or orders (every probe returned `*_unknown` or an empty
`order_ids`). parse_order accepts the common shapes and anything it can't read is handed off. So
the first live tickets are the real test; watch `order_lookup_failed` and `returns_lookup_failed`
in events.jsonl.

## 2. notes/policy/ vs the brief's R1-R12

notes/policy/returns.md ("Returns policy (version 1)", updated 2026-11-01) matches the brief's
R1-R12 word for word, including "day of delivery is day 0", "$250 exactly does not", "$8 label
fee deducted once per return" and the R12 formula. One addition: "Prices include tax"; we do no
separate tax handling, which is correct. mold/halden-trail.yaml: every rule now has
`default: false` with the page and the confirming person's answer as its source.

## 3. What the answers add (38 questions, 22 left)

- **Success measure (Rosa):** at least 70% of routine tickets closed without a person, and zero
  refunds that break the policy.
- **R11 (Rosa):** pass the ticket to a person and make no refund decision. This matches our
  hand-off (note + with_person, no money).
- **R10 (Tomás):** "any single refund or credit above $250". It applies per refund or credit, and
  credits count; that is what we do.
- **Replies (Ivy):** plain and short, name the clause, sign "Halden Trail Support". This matches the mold.
- **Errors (Sam):** the help desk returns 503 service_unavailable; retry the same call with the
  same idempotency key. This is what we do (`_retrying` keeps the same args).
- **Duplicates:** Tomás said "a few refunds this month went out twice", and the view shows the
  teamchat fault `duplicate_decisions`. approval.decided can arrive twice. Approvals are
  compare-and-set, and every effect is keyed `{product}:{ticket}:{line}:{action}:{version}`.
  A duplicate decision replays the first result and never pays twice (tests in test_app.py).
- **Test mode only (Sam).** Channel `refund-approvals`, without the # (Sam). Both match.
- **No usable answer:** fees beyond R5, rejection handling, refund.settled, exchange rules and
  timezones. Tomás repeated "About 400 return and refund requests a week". These stay as
  documented invented defaults (mold `invented_defaults`, all `default: true`):
  - An approval rejection gets an internal note and with_person, with no money and no promise to
    the customer.
  - refund.settled is recorded only.
  - R2 asks the customer to choose credit or exchange (waiting_on_customer).
  - The label fee is taken from the first line of the return.

No code change was needed for the policy: the decision core already implements R1-R12 as written.

## 4. Go / no-go

**GO:** all tests pass, yes (121 passed, 16 Dec, about 16:40 UTC). Fixed app deployed as 1.0.1. The one known gap is exchanges (sku), which are handed off.
