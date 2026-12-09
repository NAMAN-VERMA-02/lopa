---
name: lopa
description: Find, decide, erase and prove erasure of one person's data, read like a reservation chart.
colors:
  chart-paper: "#F3F5EF"
  chart-paper-raised: "#FAFBF7"
  sheet-white: "#FFFFFF"
  ink: "#182033"
  ink-muted: "#4A556B"
  ink-faint: "#555E70"
  rule: "#C8CEC2"
  rule-faint: "#DDE2D6"
  railway-blue: "#1F3F82"
  railway-blue-deep: "#18326A"
  railway-blue-pale: "#C9D4EC"
  status-delete: "#A33A2C"
  status-scrub: "#8A5B0B"
  status-scrub-bg: "#FBF1DC"
  status-redact: "#5B4596"
  status-redact-bg: "#F0EDF8"
  status-kept: "#1F3F82"
  status-kept-bg: "#E7ECF7"
  status-shared: "#2F6E62"
  status-shared-bg: "#E3F0EC"
  status-review: "#B03A2E"
typography:
  title:
    fontFamily: "Overpass, system-ui, sans-serif"
    fontSize: "20px"
    fontWeight: 800
    lineHeight: 1.25
  section:
    fontFamily: "Overpass, system-ui, sans-serif"
    fontSize: "16px"
    fontWeight: 800
    lineHeight: 1.3
  body:
    fontFamily: "Overpass, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.45
  label:
    fontFamily: "Overpass, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 600
    lineHeight: 1.4
  data:
    fontFamily: "Overpass Mono, ui-monospace, monospace"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.45
  status-code:
    fontFamily: "Overpass Mono, ui-monospace, monospace"
    fontSize: "11px"
    fontWeight: 600
    lineHeight: 1.3
rounded:
  hairline: "2px"
  control: "3px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "14px"
  lg: "20px"
  xl: "24px"
  section: "28px"
components:
  button-primary:
    backgroundColor: "{colors.railway-blue}"
    textColor: "{colors.sheet-white}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    height: "36px"
    padding: "0 16px"
  button-primary-hover:
    backgroundColor: "{colors.railway-blue-deep}"
  button-secondary:
    backgroundColor: "{colors.sheet-white}"
    textColor: "{colors.railway-blue}"
    rounded: "{rounded.control}"
    height: "36px"
  button-danger:
    backgroundColor: "{colors.status-delete}"
    textColor: "{colors.sheet-white}"
    rounded: "{rounded.control}"
    height: "36px"
  input:
    backgroundColor: "{colors.sheet-white}"
    textColor: "{colors.ink}"
    typography: "{typography.data}"
    rounded: "{rounded.control}"
    height: "36px"
  top-bar:
    backgroundColor: "{colors.railway-blue}"
    textColor: "{colors.chart-paper}"
    height: "56px"
  chart-cell:
    backgroundColor: "{colors.sheet-white}"
    textColor: "{colors.ink}"
    typography: "{typography.status-code}"
    rounded: "{rounded.hairline}"
    height: "36px"
    width: "52px"
---

# Design System: lopa

## Overview

lopa's dashboard reads a person's data the way an Indian Railways reservation chart is read: one strip per table, one numbered cell per row, a three-letter status in every cell, and the reason one selection away. The world lends four things only: the chart-paper ground and railway blue, a signage sans with tabular mono figures, chart density, and the footprint chart itself. Navigation, forms, tabs and tables stay the standard web controls an engineer already knows. Nothing loads from another host; both faces ship with the package.

## Colors

### Primary
Railway blue `#1F3F82` owns the shell (the top bar), primary actions, selection and the "kept by law" status. It is never decoration.

### Neutral
Chart paper `#F3F5EF` is the working ground; sheet white `#FFFFFF` is for cells, inputs and anything you act on; `#FAFBF7` is the reason panel. Ink `#182033` is never pure black. Two hairlines, `#C8CEC2` and `#DDE2D6`, do every divider.

### Status inks
Each decision has one ink and, where it needs to read at chart density, a pale fill: delete brick `#A33A2C` on white; scrub ochre `#8A5B0B` on `#FBF1DC`; redact violet `#5B4596` on `#F0EDF8`; kept blue on `#E7ECF7`; shared teal `#2F6E62` on `#E3F0EC`; review red `#B03A2E` as an outline. The ownership view reuses them: the person's own row is reversed in railway blue. Every pair measures at least 5:1.

### Named Rules
**The Three Letters Rule.** Colour never carries a decision alone: every cell shows its code (DEL, SCR, RED, KEP, SHR, REV; YOU, OWN, CPY) and every legend names it in words.

## Typography

Overpass (signage-derived, variable 100–900) carries the interface; Overpass Mono in tabular figures carries keys, counts, dates, hashes and status codes. Fixed rem-free pixel scale for a working screen: 20 / 16 / 14 / 13 / 12 / 11.

### Hierarchy
Page title 20/800, section 16/800, body 14/400, labels 12/600 in ink-muted, data 13 mono, status codes 11/600 mono.

### Named Rules
**The Figures Rule.** Anything a person might compare down a column is set in Overpass Mono with tabular figures; nothing else is.

## Layout

A sticky 56px blue bar with four tabs. Person and Plan use three columns: a 280px rail, the chart, a 380px reason panel; both side columns stay in view while the chart scrolls. Below 1180px the reason panel drops under the chart; below 760px everything stacks and the plan's chart comes before its summary. The run bar is pinned to the foot of the Plan tab and appears only while a prepared plan is waiting.

## Elevation & Depth

Flat. Depth comes from the bar's colour and from hairlines, never from shadows. The only outline offsets are focus rings and the selected cell.

## Shapes

2px corners on cells and codes, 3px on controls. No pills, no circles.

## Components

### Buttons
Primary railway blue, secondary white with a blue edge, danger brick red for "Run erasure" only. 36px tall, 3px corners, `aria-busy` while working.

### Inputs / Fields
White, 36px, mono text, one 1px edge that turns railway blue on focus.

### Navigation
Standard tabs in the bar; the selected tab is chart paper on blue. Arrow keys move between tabs.

### Footprint chart (signature)
A table: table name with its link distance, row count, then the row cells. Each cell is a button with the status code over the row key; selecting it fills the reason panel with the action, dates, cleared columns and the rules that apply, each marked "read in source" or "not yet verified". The same chart serves the ownership view (Person) and the decision view (Plan).

## Do's and Don'ts

### Do:
- Show the rule, the date and whether the rule was verified next to every decision.
- Label generated demo data as generated.
- Keep every divider a 1px hairline.

### Don't:
- Don't load fonts, scripts or images from another host.
- Don't use colour as the only signal for a decision.
- Don't open a modal; reasons open in the panel beside the chart.
- Don't put cards, shadows or decorative ornament on a working screen.
