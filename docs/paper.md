# lopa: erasing one person from a Postgres database under Indian law, without touching anyone else

Naman Verma · technical report, December 2026 · code and data: this repository

## Abstract

India's Digital Personal Data Protection Act, 2023 gives every person the right to have their data erased (s.12(3)), and its Rules make most obligations binding from 13 May 2027. Erasure in a real application is not `DELETE FROM users`: a person's data spreads across tables through foreign keys the schema declares, references it never declares, Rails-style polymorphic pairs, shared rows such as messages, and plain copies of an email or phone number in other people's records. At the same time, other Indian laws require keeping some of that data for years (GST invoices for 72 months after the annual return, books of account for eight years, processing logs for at least one year). lopa is a tool that resolves every row of one person, decides per row what to delete, scrub, redact or keep and cites the rule behind each decision, then runs the plan in one serializable transaction that re-plans, verifies that no copy of the person's identifiers is left outside the kept rows, and appends a hash-chained receipt. We measure three things: how well its identifier validators separate Indian identifiers from look-alikes compared with Microsoft Presidio; how much of fifteen real open-source applications' reference graphs is undeclared, and how much link inference recovers; and, on a demo database with known ground truth, how lopa compares with two common deletion strategies on copies left behind and other people's rows destroyed. The results section reports the numbers; the threats-to-validity section says what they do not show.

## 1. The problem

A data fiduciary that receives an erasure request must erase the person's data "unless retention of the same is necessary for the specified purpose or for compliance with any law for the time being in force" (DPDP Act s.12(3)). Engineering teams meet three difficulties.

1. **Finding the data.** Declared foreign keys describe only part of an application's references. Rails and Django applications frequently omit the constraint (`orders.buyer_id`), and polymorphic pairs (`notifiable_type`, `notifiable_id`) cannot be declared at all. Identifiers are also copied: an order keeps the buyer's email, a support ticket body contains a phone number.
2. **Not destroying other people's data.** A reply someone else wrote under the person's review is the other person's data. If the review is deleted and the reply's foreign key says `ON DELETE CASCADE`, the reply disappears too.
3. **Keeping what the law requires, and only that.** Rule 8(3) of the DPDP Rules requires keeping processing records for at least a year; the CGST Act s.36 requires keeping invoices for 72 months from the annual-return due date; the Companies Act s.128(5) requires books for eight financial years. A kept invoice needs the buyer's name and address, not their phone number.

## 2. Definitions

Let the *person table* P be the table whose rows are people (detected from contact columns, login credentials and incoming references, or configured). A *link* is a pair (child column, parent key), declared or inferred.

**Ownership by shortest chain.** For each table T, let d(T) be the length of the shortest chain of links from T to P. The *owner links* of T are its outgoing links to tables U with d(U) = d(T) − 1, plus every branch of a polymorphic pair that reaches P (only one branch applies per row). A row r of T belongs to the subject *exclusively* when every non-null owner link of r points at a subject row or at a row exclusive to the subject; it is *shared* when some owner links point at the subject and others at someone else. A row reached only through a non-owner link (a reply by another user under the subject's review) is someone else's. A *mention* is any other row that contains one of the subject's identifiers.

**Identifier expansion.** The identifiers searched for are those given in the request plus every identifier stored in a column of the subject's own rows (a PAN in `kyc_records`, a UPI address in `payments`), so copies of identifiers the requester did not name are also found.

**Safety invariants** the executor enforces:

- I1. No row that survives the run references a deleted row. A row that a surviving row references is kept as a *tombstone* with its personal columns scrubbed.
- I2. After the run, no identifier of the subject occurs outside rows the plan keeps by rule, or the transaction rolls back.
- I3. The run is atomic (one SERIALIZABLE transaction).
- I4. What runs is what was reviewed: the executor rebuilds the plan inside the transaction and refuses if its hash differs.

## 3. System

**Scan.** Each column is classified from its name (lexicon with "describes, not holds" exclusions such as `email_verified`) and from up to 200 sampled values passed through validators with checksums: Verhoeff for Aadhaar, the mod-36 check character for GSTIN, the holder-type letter for PAN (only `P` is an individual), Luhn for card numbers. Text and JSON columns are searched for embedded identifiers confirmed by the same validators.

**Links.** Declared keys, plus links inferred from `<stem>_id` names (with the stem's tail tokens, the child table's prefix for Rails engines such as `spree_`, self references, and agent nouns or `*_by` mapped to the person table), plus polymorphic pairs resolved from the class names present in the data. Each inferred link is checked against the data: the share of sampled child values found in the parent key decides its confidence, and links below half are dropped.

**Resolution** runs breadth-first over tables in order of d, repeating until nothing new is found (polymorphic branches can point sideways). Copies are searched in every text and JSON column with one scan per table: a C-collation substring pre-filter, then one combined regular expression that tolerates spaces, dots and hyphens inside phone and Aadhaar numbers.

**Policy.** `rules/india.yaml` lists obligations with their provision, source URL, period, start event (row date, end of the Indian financial year, GSTR-9 due date, end of relationship) and the data categories each one needs. A row is kept until the latest live obligation ends; while kept, categories none of the live obligations needs are scrubbed; when an obligation ends and the remaining ones need fewer fields, the decision records the date and the columns to scrub then (*staged retention*). Each obligation says whether it was read in the primary text.

**Plan and execution.** Scrubs and redactions first, then deletes children-first. NOT NULL and UNIQUE columns receive per-row placeholders. Redaction rewrites text and JSON in Python so JSON stays valid. Plan files hold row keys, never identifiers; receipts hold an HMAC of the identifiers.

## 4. Evaluation

Research questions:

- **RQ1** How accurately do lopa's validators recognize Indian identifiers, and how does that compare with Presidio's India recognizers?
- **RQ2** How much of real applications' reference graphs is declared, how much do names recover, and how far does that extend what an erasure can reach?
- **RQ3** On data with known ownership, does lopa leave copies or destroy other people's rows, compared with cascading over declared keys and with anonymising the account row?
- **RQ4** What does it cost at 2,000 and 20,000 users?

Every number below is generated by `lopa bench all`; the tables are copied from `bench/results/summary.md` and a test fails if they drift.

### Identifier detection (single values)

7,500 generated values, seed 2026; negatives are look-alikes (wrong check digit, impossible PAN holder type, landlines, tokens).

| kind | lopa P | lopa R | Presidio P | Presidio R |
|---|---|---|---|---|
| aadhaar | 1.000 | 1.000 | 1.000 | 1.000 |
| email | 1.000 | 1.000 | 1.000 | 1.000 |
| gstin | 1.000 | 1.000 | 0.500 | 1.000 |
| in_mobile | 0.832 | 1.000 | 0.515 | 1.000 |
| pan | 1.000 | 1.000 | 0.250 | 1.000 |
| passport | 1.000 | 1.000 | 1.000 | 1.000 |
| upi | 1.000 | 1.000 | - | - |
| vehicle_reg | 1.000 | 1.000 | 1.000 | 1.000 |
| voter_id | 1.000 | 1.000 | 1.000 | 1.000 |

### Links in real app schemas

| app | tables | declared FKs | `*_id` columns with a declared FK | recall of declared FKs from names | links found that are not declared | polymorphic pairs | tables linked to the person table: declared only -> with inferred |
|---|---|---|---|---|---|---|---|
| mastodon | 123 | 165 | 89% | 95.8% | 13 | 4 | 84 -> 88 |
| chatwoot | 114 | 21 | 8% | 100.0% | 205 | 21 | 6 -> 51 |
| forem | 135 | 142 | 68% | 97.9% | 37 | 28 | 75 -> 81 |
| lobsters | 43 | 68 | 82% | 98.5% | 2 | 5 | 26 -> 27 |
| loomio | 79 | 68 | 46% | 97.1% | 47 | 13 | 24 -> 54 |
| openfoodnetwork | 93 | 118 | 71% | 62.7% | 42 | 15 | 11 -> 52 |
| consul | 136 | 52 | 27% | 96.2% | 107 | 31 | 23 -> 68 |
| discourse | 404 | 35 | 5% | 100.0% | 655 | 16 | 4 -> 324 |
| gitlab | 1095 | 1704 | 66% | 83.3% | 578 | 25 | 397 -> 974 |
| maybe (held out) | 59 | 52 | 66% | 96.2% | 11 | 11 | 9 -> 35 |
| fat_free_crm (held out) | 43 | 8 | 14% | 100.0% | 31 | 13 | 0 -> 19 |
| osem (held out) | 53 | 0 | 0% | none declared | 77 | 6 | 0 -> 25 |
| rubygems (held out) | 61 | 46 | 49% | 100.0% | 30 | 6 | 15 -> 31 |
| openstreetmap (held out) | 56 | 64 | 86% | 79.7% | 1 | 5 | 44 -> 44 |
| codetriage (held out) | 12 | 4 | 27% | 100.0% | 11 | 0 | 1 -> 3 |

Pooled recall of declared keys: 85.5% on the 9 apps the rules were tuned on, 91.4% on the 6 held-out apps.

### Erasure strategies on the demo database

30 people erased from a 1,000-user demo database (seed 2026).

| strategy | failed | copies left outside record tables | copies left in record tables | other people's rows destroyed | tax/company records destroyed | median s/person |
|---|---|---|---|---|---|---|
| declared_cascade | 0 | 79 | 123 | 266 | 0 | 0.1272 |
| anonymize_account | 0 | 156 | 123 | 0 | 0 | 0.0853 |
| lopa | 0 | 0 | 96 | 0 | 0 | 1.4868 |

### Scale

| users | rows | scan s | resolve p50/p95 s | plan p50/p95 s | erase p50 s |
|---|---|---|---|---|---|
| 2,000 | 42,992 | 2.52 | 0.224 / 0.295 | 0.481 / 0.778 | 1.572 |
| 20,000 | 431,439 | 16.95 | 2.038 / 3.128 | 5.442 / 7.828 | 10.087 |

Machine: Windows AMD64, Python 3.12.10, embedded Postgres 16.

### Findings

- **RQ1.** On values alone, lopa's checksummed validators separate every identifier kind from its look-alikes except Indian mobiles: a Bengaluru landline written as `80-2xxxxxxx` is ten digits starting with 8, indistinguishable from a mobile without context. Presidio's India recognizers find every positive at their default threshold but also accept look-alikes (wrong GSTIN check characters, PAN-shaped codes with impossible holder types); without context words their scores fall below 0.5 for PAN, phone, passport and voter ID.
- **RQ2.** Declared foreign keys are a poor map of who owns what. Discourse declares keys for 5% of its `*_id` columns, Chatwoot for 8%, OSEM for none. Followed through declared keys only, an erasure reaches 4 of Discourse's tables from `users`; with inferred links it reaches 324. Name inference recovers 85.5% of declared keys on the nine apps the rules were tuned on and 91.4% on six held-out apps; misses concentrate in Open Food Network (Spree prefixes and aliases) and GitLab (namespaced and differently named parents).
- **RQ3.** Cascading over declared keys destroyed other people's rows (orders, items and messages reached through a seller account) and still left copies; anonymising the account row destroyed nothing but left the most copies. lopa left no copy outside rows kept by rule and destroyed no one else's row. The copies lopa leaves are inside orders and payments that the rules keep, which is the intended behaviour, not a residue.
- **RQ4.** At 20,000 users (431k rows) a lookup takes about two seconds and a full verified erasure about ten, on a 2-core laptop. The dominant cost is searching every text column for copies; making that search run in the C collation with a substring pre-filter, one scan per table, cut lookups from 13 s to about 2 s.


## 5. Threats to validity

- **The demo database is the author's.** RQ3 measures whether the mechanics work on traps the author planted, not how often those traps occur. It is not evidence about any real company.
- **The identifier corpus is generated.** Negatives were chosen to be hard (wrong check digits, impossible PAN holder types, Bengaluru landlines written as ten digits) but they are still the author's choice.
- **RQ2 is schema-only.** Recall is measured against declared keys. Inferred links that are not declared are unlabelled: some are real undeclared references, some are wrong. A 30-row random sample per app is in `bench/audit/` for a person to label; until then precision is unknown.
- **The link rules were tuned on nine of the apps.** Six further apps were pinned before the final rules were run on them and are reported separately. One rule (suffix matching) was removed after a spot check of tuning-set output, after the held-out apps had been run once.
- **Timings come from one laptop** (Intel i3-1215U, 7.7 GB RAM, Windows, embedded Postgres 16).
- **Legal rules.** Several obligations are marked unverified, and no lawyer has reviewed the rule file.

## 6. Limitations

Postgres only. Ownership is traced through single-column links only (composite foreign keys are honoured by the delete safety check, not by resolution). Names are not detected inside free text. A mobile number written in groups of two digits is missed by the text search. Scrubbing a unique column that another table references by value fails the transaction rather than repairing it. Vector stores, object storage and backups are out of scope.

## 7. Related work

GDPRbench (Shastri et al., "Understanding and Benchmarking the Impact of GDPR on Database Systems", PVLDB 13(7), 2020) measures the cost of GDPR features in storage systems; lopa addresses the application layer above it. Ethyca's open-source Fides automates data-subject requests from manually annotated datasets; lopa infers the annotation and the links. Foreign-key discovery has a long line of work (Rostin et al., WebDB 2009; Zhang et al., PVLDB 3(1), 2010; Chen et al., PVLDB 7(13), 2014); lopa uses a deliberately simple name-and-containment approach and reports where it fails. Semantic column typing (Hulsebos et al., Sherlock, KDD 2019) learns types from values; lopa uses checksummed validators because Indian identifiers carry check digits. Erasing a person from trained models (Bourtoule et al., Machine Unlearning, IEEE S&P 2021) is out of scope.

References above were checked from memory; verify them before citing this report.
