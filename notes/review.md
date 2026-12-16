# Review before mark_build_complete

Status: **draft from the factory-contract-check run (16 Dec, 15:44 UTC)**. Sections 2 and 3
need the Halden Trail discovery (the 30 answers and the policy pages). Those only exist once the
Halden build is on hold, so this file is regenerated and finished during the hold.

## 1. Real tool names and argument schemas vs the executor

The contract-check world's tool names differ from the brief:

| Brief / executor name | Contract-check world |
|---|---|
| payments_get_order | payments_get |
| payments_credit | payments_issue_credit |
| helpdesk_set_status: waiting_on_customer, with_person, solved | helpdesk_set_status: open, pending, solved, closed |
| helpdesk_note | not offered |
| helpdesk_customer_returns, payments_find_orders | not offered |
| payments_exchange, payments_replacement, payments_label | not offered |
| (unused) | helpdesk_merge, helpdesk_search, teamchat_post |

Other differences:
- payments_refund takes `order_id, amount, reason, idempotency_key`. It has no `line_id`. Our
  idempotency key still includes the line, so two lines on one order stay two separate refunds.
- Every response is wrapped as `{ok, data: {status, replayed, response, tool}, error, grade}`.
  The client already unwraps it (the ticket was read correctly).
- A bad argument comes back as `{"ok": false, "error": {"code": "invalid_args", "message": "<tool>: check arguments"}}`.
- Delivery kind `schedule.daily_summary` arrived with request_id `schedule-1`. We rejected it.

What this broke in the run: CK-1 and CK-2 could not look up their order (tool name), and the
hand-off failed. There was no note tool, and `status=with_person` is not in the enum.

Fixes (in code now, with tests in tests/test_worldapi_real_names.py):
- `TOOL_ALIASES` in app/worldapi.py. The first name the token offers is used
  (payments_get_order -> payments_get, payments_credit -> payments_issue_credit, and others).
- `ENUM_ALIASES`. A value is mapped onto the schema's own enum: with_person -> open,
  waiting_on_customer -> pending, solved -> solved. A value that can't be mapped raises, and the
  ticket is handed off.
- The note effect is skipped (logged as `note_skipped`) when the world offers no note tool, so
  the hand-off still sets the status.
- `schedule.*` deliveries get a read-only summary built from our decision records:
  handled, with no world writes.

Table produced by `uv run python scripts/review_schemas.py notes/worlds/check-order-1/world_tools.json`:

World snapshot: `notes/worlds/check-order-1/world_tools.json` (app token, 11 tools)

| executor tool | real tool | real required args | filled from | problems |
|---|---|---|---|---|
| helpdesk_get_ticket | helpdesk_get_ticket | ticket_id | ticket_id<-ticket_id | ok |
| helpdesk_reply | helpdesk_reply | idempotency_key, text, ticket_id | idempotency_key<-idempotency_key; text<-body; ticket_id<-ticket_id; not sent (no such arg): order_id | ok |
| helpdesk_note | - | - | - | not offered by the app token |
| helpdesk_set_status | helpdesk_set_status | idempotency_key, status, ticket_id | idempotency_key<-idempotency_key; status<-status; ticket_id<-ticket_id; status map with_person->open, waiting_on_customer->pending, solved->solved; not sent (no such arg): order_id | ok |
| helpdesk_customer_returns | - | - | - | not offered by the app token |
| payments_get_order | payments_get | order_id | order_id<-order_id | ok |
| payments_find_orders | - | - | - | not offered by the app token |
| payments_refund | payments_refund | amount, idempotency_key, order_id, reason | amount<-amount; idempotency_key<-idempotency_key; order_id<-order_id; reason<-reason; not sent (no such arg): line_id, ticket_id | ok |
| payments_credit | payments_issue_credit | amount, idempotency_key, order_id, reason | amount<-amount; idempotency_key<-idempotency_key; order_id<-order_id; reason<-reason; not sent (no such arg): line_id, customer, ticket_id | ok |
| payments_exchange | - | - | - | not offered by the app token |
| payments_replacement | - | - | - | not offered by the app token |
| payments_label | - | - | - | not offered by the app token |
| teamchat_request_approval | teamchat_request_approval | amount, channel, idempotency_key, reason, subject | amount<-amount; channel<-channel; idempotency_key<-idempotency_key; reason<-reason; subject<-subject; not sent (no such arg): body, ticket_id, order_id | ok |
| teamchat_get_approval | teamchat_get_approval | approval_id | approval_id<-approval_id | ok |

Real tools the executor does not use: helpdesk_merge, helpdesk_search, teamchat_post

To redo this for Halden during the hold, run
`uv run python scripts/review_schemas.py notes/worlds/<halden order_id>/world_tools.json`.
Every row must say `ok`. This matters most for helpdesk_customer_returns: if it is missing or
renamed, R11's ">3 returns" check gets no count, and every ticket is handed off.

## 2. notes/policy/ vs the brief's R1-R12

Pending: the Halden discovery saves the policy pages to notes/policy/. In the contract-check
world, policy_list returned `unknown_tool`.

## 3. What the 30 answers add to the brief

Pending: conversations/<halden order_id>.jsonl. Fees, limits, refund.settled handling,
rejection handling and reply style will be checked against mold/halden-trail.yaml.

## 4. Go / no-go

**GO for the hold:** all tests pass, yes (115 passed, 16 Dec, about 16:05 UTC). The final go for mark_build_complete depends on sections 1-3 being redone on the Halden world during the hold.
