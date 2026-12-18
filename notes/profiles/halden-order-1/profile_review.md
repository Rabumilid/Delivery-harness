# World profile: halden-order-1

Scenario `halden-trail` (Halden Trail returns desk); built 2026-12-18T12:28:23+00:00.

## Time

- clock origin 2026-12-13T23:00:00Z; run deadline 03:00; phase order (frozen); real limit 21600 s
- time zone: **America/New_York** (brief text: 'US Eastern')
- delivery deadline: **unknown** (not stated in view)

## People

| id | name | role | suggested questions |
|---|---|---|---|
| rosa | Rosa Mendes | head-of-customer-operations | How do you measure success? / Which tickets should come to your team? |
| tomas | Tomás Reyes | finance-lead | Which refunds need your approval? |
| ivy | Ivy Chen | support-team-lead | How do we handle late returns? / How should replies read? |
| sam | Sam Okoro | it-engineer | What errors should we expect? |

## Kinds named in the brief

| kind | channel |
|---|---|
| `ticket.created` | delivery |
| `approval.decided` | webhook |
| `refund.settled` | webhook |

## Tools

| tool | access | conf. | roles | money | irrev. | idem. | for | why |
|---|---|---|---|---|---|---|---|---|
| `ask_person` | harness | high | harness.ask_person |  |  |  | factory | harness tool (factory contract) |
| `helpdesk_customer_returns` | read | inferred | lookup.customer_return |  |  |  | factory+app | no verb in name; description reads like a lookup; no idempotency key |
| `helpdesk_get_ticket` | read | high | lookup.ticket |  |  |  | factory+app | read verb 'get' and no idempotency key |
| `helpdesk_note` | write | high | message.note |  |  | idempotency_key | factory+app | takes idempotency_key |
| `helpdesk_reply` | write | high | message.reply |  |  | idempotency_key | factory+app | takes idempotency_key |
| `helpdesk_set_status` | write | high | status.set |  |  | idempotency_key | factory+app | takes idempotency_key |
| `mark_build_complete` | harness | high | harness.mark_build_complete |  |  |  | factory | harness tool (factory contract) |
| `payments_credit` | write | high | money.credit | yes | yes | idempotency_key | factory+app | takes idempotency_key; money argument(s) ['amount']; irreversible: money, an irreversible verb, or a verb not known to be reversible |
| `payments_exchange` | write | high | action.exchange, irreversible.exchange |  | yes | idempotency_key | factory+app | takes idempotency_key; irreversible: money, an irreversible verb, or a verb not known to be reversible |
| `payments_find_orders` | read | high | search.order |  |  |  | factory+app | read verb 'find' and no idempotency key |
| `payments_get_order` | read | high | lookup.order |  |  |  | factory+app | read verb 'get' and no idempotency key |
| `payments_label` | write | high | action.create |  |  | idempotency_key | factory+app | takes idempotency_key |
| `payments_refund` | write | high | money.refund | yes | yes | idempotency_key | factory+app | takes idempotency_key; money argument(s) ['amount']; irreversible: money, an irreversible verb, or a verb not known to be reversible |
| `payments_replacement` | write | high | action.replacement, irreversible.replacement |  | yes | idempotency_key | factory+app | takes idempotency_key; irreversible: money, an irreversible verb, or a verb not known to be reversible |
| `policy_list` | read | high | policy.list |  |  |  | factory+app | read verb 'list' and no idempotency key |
| `policy_read` | read | high | policy.read |  |  |  | factory+app | read verb 'read' and no idempotency key |
| `practice_reset` | harness | high | harness.practice_reset |  |  |  | factory | harness tool (factory contract) |
| `report_change_live` | harness | high | harness.report_change_live |  |  |  | factory | harness tool (factory contract) |
| `teamchat_get_approval` | read | high | approval.get |  |  |  | factory+app | read verb 'get' and no idempotency key |
| `teamchat_post` | write | high | notify.post |  |  | idempotency_key | factory+app | takes idempotency_key |
| `teamchat_request_approval` | write | high | approval.request |  |  | idempotency_key | factory+app | takes idempotency_key; asks for approval (amount is the request, not a payment) |
| `view` | harness | high | harness.view |  |  |  | factory | harness tool (factory contract) |

## Schema map

| entity.path | type | concept | tool | examples |
|---|---|---|---|---|
| customer_return.count | int |  | helpdesk_customer_returns | 0 |
| customer_return.customer | id | customer_id | helpdesk_customer_returns | cust-108, cust-118, cust-133 |
| customer_return.days | int |  | helpdesk_customer_returns | 90 |
| customer_return.returns | list |  | helpdesk_customer_returns |  |
| order.customer | id | customer_id | payments_get_order | cust-131, cust-101, cust-102 |
| order.delivered_on | iso_date | delivered_at | payments_get_order | 2026-12-08, 2026-12-01, 2026-11-28 |
| order.dispute_open | bool |  | payments_get_order | False |
| order.email | email | email | payments_get_order |  |
| order.gift | bool |  | payments_get_order | False |
| order.id | id |  | payments_get_order | HO-131, HO-101, HO-102 |
| order.lines[*] | collection |  | payments_get_order |  |
| order.lines[*].credited | int_cents |  | payments_get_order | 0 |
| order.lines[*].final_sale | bool |  | payments_get_order | False |
| order.lines[*].line_id | id |  | payments_get_order | L1, SHIP |
| order.lines[*].list_price | int_cents |  | payments_get_order | 2400, 18000, 42000 |
| order.lines[*].name | text |  | payments_get_order |  |
| order.lines[*].paid | int_cents |  | payments_get_order | 2400, 18000, 42000 |
| order.lines[*].parts | list |  | payments_get_order |  |
| order.lines[*].qty | int |  | payments_get_order | 1 |
| order.lines[*].refunded | int_cents |  | payments_get_order | 0 |
| order.lines[*].remaining | int_cents |  | payments_get_order | 2400, 18000, 42000 |
| order.lines[*].sku | text |  | payments_get_order |  |
| order.order_ids | list |  | payments_find_orders |  |
| ticket.merged_into | unknown |  | helpdesk_get_ticket |  |
| ticket.notes | int |  | helpdesk_get_ticket | 0 |
| ticket.replies | int |  | helpdesk_get_ticket | 0 |
| ticket.text | text |  | helpdesk_get_ticket |  |
| ticket.ticket.channel | enum |  | helpdesk_get_ticket | email |
| ticket.ticket.created_at | iso_datetime | created_at | helpdesk_get_ticket | 2026-12-14T08:10:00-05:00, 2026-12-14T08:20:00-05:00, 2026-12-14T08:40:00-05:00 |
| ticket.ticket.customer | id | customer_id | helpdesk_get_ticket | cust-cko-1, cust-cko-2, cust-131 |
| ticket.ticket.email | email | email | helpdesk_get_ticket |  |
| ticket.ticket.id | id |  | helpdesk_get_ticket | CK-1, CK-2, TK-131 |
| ticket.ticket.kind | enum |  | helpdesk_get_ticket | message |
| ticket.ticket.order_id | id |  | helpdesk_get_ticket | CKO-1, CKO-2, HO-131 |
| ticket.ticket.status | enum | status | helpdesk_get_ticket | open |
| ticket.ticket.text | text |  | helpdesk_get_ticket |  |
| ticket.ticket_id | id |  | helpdesk_get_ticket | CK-1, CK-2, TK-131 |

## Probe

- calls 0, 0.0 s

## Notes

- tool helpdesk_customer_returns: read inferred from its description; check in review
- delivery deadline not stated in view: use the contract default (60 s)
