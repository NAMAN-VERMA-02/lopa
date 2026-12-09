---
version: 1
slug: "src-lopa-web-index-html"
primary_target: "src/lopa/web/index.html"
related_targets: []
---

Scope: lopa's local dashboard (src/lopa/web), Operate mode. Audience: backend engineers at Indian startups erasing one person's data from Postgres; secondary: privacy officers keeping receipts.

## Direction contract

THESIS: A person's footprint is read the way a coach reservation chart is read: one strip per table, one numbered cell per row, a three-letter status in each cell, the reason one click away. It refuses the category default of summary cards over a generic data table.

OWN-WORLD: chart-paper ground #F3F5EF, Indian Railways blue #1F3F82 for the shell band and selection, ink #182033 never pure black, 1px hairlines #C8CEC2 for every divider, no cards, no decorative shadows. Status inks: DEL brick #A33A2C, SCR ochre #8A5B0B on #FBF1DC, RED violet #5B4596, KEP blue on #E7ECF7, SHR teal #2F6E62 on #E3F0EC, REV outlined red. Overpass for the interface, Overpass Mono in tabular figures for keys, counts and dates.

STORY: The engineer sees every row of this person, which link reached it, what lopa will do to it and which law says so; trusts that no one else's rows are touched; types ERASE, runs it, and keeps the receipt.

FIRST VIEWPORT: 56px blue top bar with the wordmark, four standard tabs (Database, Person, Plan, Receipts) and the database label at right. Person tab: 280px left rail with the lookup form, identifier kinds searched and warnings; centre the chart, a "Chart prepared" strip with plan id, time and counts, the status legend, then one row per table with its numbered cells; 380px right panel with the selected cell's reason and citation; a run bar pinned at the foot with the typed confirmation. Signature move: the footprint chart.

FORM: assigned direction, candidate 3 of 7 on my ordered list (Indian Railways reservation chart). seed:f561e15814101b04

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
