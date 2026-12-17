# 07 · Discovery and the mold

**Discovery** means interviewing the client's people (`ask_person`) and reading their documents (`policy_list`, `policy_read`) before building. Sim Hours hides requirements in the people's answers and scores how many we surface (the "discovery" axis).

## How discovery picks people and questions (harness/discovery.py)

1. Call `view` to get the people, each with an id, name, role and `suggested_questions` (:129-130).
2. Match the people we expect by id, then first name, then role (:58-70). Run 1 bug: "tom" matched "cus**tom**er", so Tomás was mis-routed. Now we match the first name as a whole word (:63-66, commit 06bbe14).
3. **Halden orders:** for each person, in the order Tomás → Rosa → Ivy → Sam (:44), first ask their own suggested questions, then a script of short one-topic questions, each sent to the person who owns that topic (:22-43, :85-99).
4. **Any other client:** only each person's *first* suggested question (:100-106). This is the main discovery gap for Friday.
5. **Budget:** at most 30 questions of the 60 the world allows (:17). Every question is under 500 characters (:107).
6. **Stop rules:** if a person gives an answer they already gave, the topic is marked dead. After 2 repeats, that person is skipped (:140-154). If the world says `phase_closed` or budget, stop (:162-163).
7. **Resumable:** questions already in `conversations/<order_id>.jsonl` are not asked again (:116-120, 137-138).
8. Then read every policy page, using the argument name from the world's own schema (:168-197).

If discovery fails, the build still continues on the mold's documented defaults (harness/orders.py:162-165; test_discovery_failure_does_not_sink_the_build).

## What the runs taught us

| | Run 1 (`run1-halden-order-1.jsonl`) | Run 2 (`run2-halden-order-1.jsonl`) |
|---|---|---|
| Questions | 38: Rosa 12, Ivy 14, Sam 8, Tomás 4 | 25: Tomás 6, Rosa 4, Ivy 9, Sam 6 |
| Answer repeats an earlier one, word for word | **18 of 38** (counted from the file) | 5 of 25 |
| Generic non-answer ("I can walk you through…", "Ask me about…") | 2 | 1 |
| Hidden requirements surfaced | 13 of 17 (events.jsonl line 3391) | 15 of 17 (notes/last_grade.json) |

Lessons that changed the code (commit 06bbe14):
- **Ask each person only about what they own.** Rosa answered "About 400 return and refund requests a week" to 7 different questions in run 1.
- **Their own suggested questions earn the most.** They now go first.
- **Stop on repeats.** A repeated answer means the topic is exhausted for that person.
- **Tomás first.** Money questions (approval scope, fees, double refunds) belong to finance.

Still wasted in run 2: tomas-credit and tomas-reject got the R10 text again; rosa-holiday and rosa-season got the same line; sam-dupes got the channel text (notes/interview-prep.md §5). Requirements 6 and 17 were "not disclosed" by the grader, so we don't know what they are.

## The mold format

`mold/halden-trail.yaml` is the client's rules written as data. Each rule has its text, the parameters it uses, its **source** (where the value came from), a **default** flag (`false` = confirmed by the page or a person, `true` = invented by us), and a **reason** (how we apply it).

Real example (mold/halden-trail.yaml:49-51):

```yaml
- {id: R10, text: "Any single refund or credit ABOVE the limit waits for approval in refund-approvals; exactly the limit does not.",
   parameters: [approval_limit_cents], source: "policy page 'returns' (Returns policy version 1, updated 2026-11-01), notes/policy/returns.md; Tomas (tomas-s1: $250 exactly does not)", default: false,
   reason: "credits treated like refunds (brief says refund or credit)"}
```

The numbers sit in `policy_v1` (:9-19) and `policy_v2_fallback` (:20-24).

**Honest note on what the mold drives.** Code reads only `policy_v1` and `policy_v2_fallback` (app/policy.py:41-56). The rule texts, sources, reasons, `invented_defaults` and `replies` are documentation: the R1-R12 *logic* is written by hand in app/decide.py. Changing a rule's text in the mold changes nothing at run time. A generic Friday harness needs the mold to drive more than numbers, or needs generated code that is checked against it. See [11](11-status-and-friday-gaps.md).

**Who wrote it.** Claude Code wrote the mold during the build (commit 9adbec1), then changed every rule to `default: false` with sources after run 1's discovery and the policy page (commit 9f0f0b7). The harness itself does not write or update the mold.

## Defaults that are still unconfirmed (`default: true`, mold :67-73)

| Default | Why it is still a guess |
|---|---|
| R2: the customer chooses credit or exchange; we ask and wait | Ivy did not answer ivy-8 |
| An exchange needs a target `sku`, so it is handed off | the tool schema requires it; no rule says how to pick one |
| Approval rejected → internal note + with_person, no promise | Tomás did not answer |
| `refund.settled` is recorded only | no answer from tomas-3 / tomas-s3 |
| Label fee comes off the first line; R7 is applied before the fee | invented order of operations |
| R11 hand-off: internal note only, no customer reply | Rosa said "pass to a person"; the reply behaviour is ours |

Also invented (NOTES.md:118-133), and not listed in the mold's `invented_defaults`:
- the label fee also applies to store credit;
- R8 gift credit goes to `order.customer_id`.

The second is the leading suspect for the TK-107 / TK-126 misses, which is *unverified* without the debrief.
