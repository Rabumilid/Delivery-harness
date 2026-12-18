# World profile: box-order-1

Scenario `crate-and-thistle` (Crate & Thistle member desk); built 2026-12-18T21:09:46+00:00.

## Time

- clock origin 2026-12-18T06:00:00Z; run deadline 18:00; phase order (unknown); real limit 3600 s
- time zone: **America/Chicago** (brief text: 'US Central')
- delivery deadline: **60** (brief text: 'Answer each delivery within 60 sec')

## People

| id | name | role | suggested questions |
|---|---|---|---|
| maya | Maya Okafor | head-of-member-care | How do you decide skip, pause and cancel requests today? |
| dev | Dev Patel | packing-lead | What must the morning packing report contain? |
| ines | Ines Duarte | finance-controller | How much credit do members get for a missing item? |
| tom | Tom Reyes | food-safety-lead | What should happen when a member mentions an allergy? |

## Kinds named in the brief

| kind | channel |
|---|---|
| `ticket.created` | delivery |
| `schedule.packing_report` | schedule |
| `approval.decided` | webhook |

## Tools

| tool | access | conf. | roles | money | irrev. | idem. | for | why |
|---|---|---|---|---|---|---|---|---|
| `approvals_request` | write | high | approval.request |  |  |  | app | write verb 'request_approval'; asks for approval (amount is the request, not a payment) |
| `chat_post` | write | high | notify.post |  |  |  | app | write verb 'post' |
| `credits_issue` | write | high | money.issue | yes | yes |  | app | write verb 'issue'; money argument(s) ['amount_cents']; irreversible: money, an irreversible verb, or a verb not known to be reversible |
| `desk_get_ticket` | read | high | lookup.ticket |  |  |  | app | read verb 'get' and no idempotency key |
| `desk_note` | write | high | message.note |  |  |  | app | write verb 'note' |
| `desk_reply` | write | high | message.reply |  |  |  | app | write verb 'reply' |
| `desk_set_status` | write | high | status.set |  |  |  | app | write verb 'set_status' |
| `pack_list_boxes` | read | high | search.pack_box |  |  |  | app | read verb 'list' and no idempotency key |
| `subs_cancel` | write | high | action.cancel, irreversible.cancel |  | yes |  | app | write verb 'cancel'; irreversible: money, an irreversible verb, or a verb not known to be reversible |
| `subs_get_customer` | read | high | lookup.customer |  |  |  | app | read verb 'get' and no idempotency key |
| `subs_get_subscription` | read | high | lookup.subscription |  |  |  | app | read verb 'get' and no idempotency key |
| `subs_pause` | write | high | action.pause |  |  |  | app | write verb 'pause' |
| `subs_skip_box` | write | high | action.skip |  |  |  | app | write verb 'skip' |
| `subs_swap_item` | write | high | action.swap |  |  |  | app | write verb 'swap' |

## Schema map

| entity.path | type | concept | tool | examples |
|---|---|---|---|---|
| customer.credits_this_month_cents | int_cents |  | subs_get_customer | 0 |
| customer.id | id |  | subs_get_customer | C5 |
| customer.name | text |  | subs_get_customer |  |
| customer.type | enum |  | subs_get_customer | founding |
| pack_box.boxes[*].plan | text |  | pack_list_boxes |  |
| pack_box.boxes[*].subscription_id | id |  | pack_list_boxes | S2, S20, S21 |
| pack_box.ship_date | iso_date |  | pack_list_boxes | 2026-12-19 |
| subscription.box_price_cents | int_cents |  | subs_get_subscription | 6000 |
| subscription.customer_id | id | customer_id | subs_get_subscription | C1 |
| subscription.id | id |  | subs_get_subscription | S1 |
| subscription.items[*].allergens | list |  | subs_get_subscription |  |
| subscription.items[*].name | text |  | subs_get_subscription |  |
| subscription.items[*].sku | id |  | subs_get_subscription | SKU-PASTA, SKU-CURRY |
| subscription.items[*].swap_to | id |  | subs_get_subscription | SKU-RICE,  |
| subscription.next_ship_date | iso_date |  | subs_get_subscription | 2026-12-22 |
| subscription.plan | text |  | subs_get_subscription |  |
| subscription.status | enum | status | subs_get_subscription | active |
| ticket.created_at | iso_datetime | created_at | desk_get_ticket | 2026-12-18T10:00:00-06:00 |
| ticket.customer_id | id | customer_id | desk_get_ticket | C1 |
| ticket.id | id |  | desk_get_ticket | T1 |
| ticket.status | enum | status | desk_get_ticket | open |
| ticket.subscription_id | id |  | desk_get_ticket | S1 |
| ticket.text | text |  | desk_get_ticket |  |

## Probe

- calls 0, 0.0 s

## Notes

