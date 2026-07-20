# Schema-Conformant Integration Demo

A small working pipeline built against **Zus Health's publicly published [FHIR Relational Schema Data Dictionary](https://docs.zushealth.com/docs/data-dictionary)**, as a hands-on writing sample for the Staff Integrations Engineer application.

**Live demo: https://zus-health-demo.vercel.app** — open the Source Data tab to see the raw HL7 input, then click **Run pipeline** to execute the actual `transform.py` in your browser (via Pyodide) and watch the other views generate from its output.

Not affiliated with or endorsed by Zus Health. No real patient data — every HL7 message in `data/` is synthetic. No live Zus API, credentials, or private endpoints are used anywhere in this project; everything is built from what's publicly documented.

## Overview

Two synthetic HL7v2 ADT feeds — one styled like an EHR API feed, one styled like a regional HIE feed — are parsed and mapped field-for-field into Zus's documented `condition` and `allergy_intolerance` tables (plus their `_code_coding` support tables). For each record the pipeline:

- **maps** HL7v2 `DG1` / `AL1` segments into the documented relational columns, using the HL7-designated fields (e.g. `AL1-2` for allergen category, `DG1-3.3` for coding system);
- **generates a conformant FHIR R4 resource** (`Condition` / `AllergyIntolerance`) into each row's `resource_json` column — real code-system URIs (ICD-10-CM, SNOMED CT, RxNorm), status `CodeableConcept`s, patient references, allergy `reaction.severity`;
- **validates** required fields and documented enumerated values;
- **detects cross-feed duplicates** — the same patient + code arriving from more than one feed, the same reconciliation problem as merging an EHR feed against an HIE feed;
- **computes integration-health metrics** — per-feed volumes, feed freshness/latency, error rate, and derived alerts.

A static site renders four views: an **Aggregated Patient View**, an **Integration Health / QA dashboard**, the generated **FHIR Resources**, and the raw **Source Data** (the exact HL7 that was ingested). A parallel `sql/` folder expresses the same validation and duplicate-detection logic as warehouse SQL.

**The page generates its own output.** On load, only the raw **Source Data** (the input) is shown — the Patient View, QA dashboard, and FHIR views start empty. A "Run pipeline" button then executes the *actual* `transform.py` in the browser via [Pyodide](https://pyodide.org) (CPython in WebAssembly) on the raw HL7 feeds, and the derived views are generated live from that output. So the data on the page is demonstrably produced by the code in this repo, not hand-authored. Pyodide is lazy-loaded only on click, so the default page stays fast; the build-time JSON is kept as a fallback if the browser can't reach the Pyodide CDN. The transform is refactored around a pure `run_pipeline(feeds)` function that is the single source of truth: `main()` calls it at build time and the browser calls the same function live.

This intentionally covers only the two resource families (`condition`, `allergy_intolerance`) whose exact column definitions, data types, nullability, and enumerated values were directly verified against the published dictionary — nothing here is guessed or invented schema.

## Architecture

```mermaid
flowchart LR
    A["Synthetic HL7v2 ADT feeds\n(feed_athenahealth.hl7\nfeed_regional_hie.hl7)"] --> B["Python pipeline\ntransform.py"]
    B --> C["Map to Zus's documented schema\ncondition / allergy_intolerance\n+ _code_coding tables"]
    C --> J["Generate FHIR R4 resource\ninto resource_json"]
    C --> D["Validate\nrequired fields + documented enums"]
    C --> E["Duplicate detection\nsame patient + code, 2+ feeds"]
    C --> K["Integration-health metrics\nvolume · freshness · alerts"]
    J --> F["JSON artifacts\nsite/data/*.json"]
    D --> F
    E --> F
    K --> F
    F --> G["Static site (vanilla HTML/CSS/JS)"]
    G --> H["Aggregated Patient View"]
    G --> I["Integration Health / QA"]
    G --> L["FHIR Resources"]
    G --> M["Source Data (raw HL7)"]
    C -.same logic, warehouse-side.-> N["sql/queries.sql"]
```

## What this exercises from the role

| Staff Integrations Engineer responsibility | Where it shows up here |
|---|---|
| "parsing messy HL7 payloads" | `transform.py` HL7v2 parser; a deliberately malformed message (missing codes/severity) exercises the failure paths |
| "State HIE and ADT feeds" | The two inputs are an EHR-style feed and a regional HIE feed, ADT `A08` |
| Healthcare interoperability standards (HL7, **FHIR**, ADT) | HL7v2 → **FHIR R4** resource → relational columns, end to end |
| "Establish automated QA and validation frameworks" | Required-field + documented-enum validation, emitted as a structured report |
| "monitoring and observability … alerting, dashboards, automated diagnostics" | Integration-health dashboard: per-feed volume, freshness/latency, error rate, derived alerts |
| "Strong SQL skills … large, messy datasets" | `sql/schema.sql` (DDL with enum `CHECK`s) + `sql/queries.sql` (dedupe / QA / feed-health) |
| Reconciliation across sources | Cross-feed duplicate detection, incl. the honest limitation where the same condition coded in two terminologies is *not* caught |
| "AI-native development" | Built with Claude Code; see the working style in the alternatives below |

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| Transform / validation / dedupe / FHIR | Python 3, standard library only | Matches how this integration tooling actually gets built day-to-day (Python automation, AI-assisted via Claude Code); no dependencies to install to run it |
| Warehouse-side analysis | PostgreSQL-dialect SQL (`sql/`) | Shows the same logic is portable to the DB, where on-call engineers answer these questions ad hoc |
| Data interchange | Plain JSON files, generated at build time | The site is a static artifact — no server needed to view it, no backend to keep running |
| Frontend | Vanilla HTML / CSS / JS, no framework, no build step | Fastest path to something a reviewer can open directly (or deploy in one step) with zero tooling friction |
| Hosting | Vercel (static) | Free, zero-config for a static folder, gives a shareable URL |

### Alternatives considered

- **Next.js + TypeScript, deployed on Vercel with a serverless API route running the transform on request.** More "production-shaped" and would let the pipeline run live instead of at build time, but it's overkill for a static writing sample — it adds a build step and a runtime dependency for no real benefit here, since the input data doesn't change.
- **Node/TypeScript for the transform step instead of Python**, to keep the whole stack in one language. Rejected because Python is what's actually used for this kind of integration tooling in the day job this demo is meant to reflect, so using it here is more representative of real working style, not just a portfolio flex.
- **FastAPI backend + React frontend**, closer to a real production integration service (live endpoint, request/response, actual FHIR bundle ingestion). This is the natural "next version" of this project if it's worth extending, but wasn't necessary to make the point for a writing sample.

## Production considerations (deliberately out of scope for a static sample)

Things a real Zus integration needs that a static writing sample shouldn't fake — noted here to show they're understood, not overlooked:

- **Language.** Python is the right tool for this ingest/transform script and reflects real AI-assisted automation work. In production, the long-running, concurrent transmission services (feed listeners, delivery workers) are where **Go** earns its place — the split I'd expect on the team.
- **Transmission / delivery.** This demo ingests files and writes JSON. A production integration terminates real channels: **HL7/MLLP** or API push for ADT, **SFTP** drops for batch rosters and labs, and **event-driven** delivery (queue/webhook) outbound to Builders. Idempotency matters — the pipeline already uses deterministic resource IDs (`uuid5` of source + patient + code) so replays don't duplicate.
- **Monitoring / observability.** The health dashboard here is the seed of what becomes real alerting: feed-freshness SLAs (a silent feed is the classic incident), volume-anomaly detection, and validation-error-rate thresholds wired to paging.
- **Patient matching & roster management.** This demo assumes the `UPID` is already resolved. Assigning it — demographic matching / MPI when no shared ID exists — and managing customer **rosters** (ingest, reconcile, lifecycle) are named responsibilities and the genuinely hard part; they're the roadmap, not something I'd hand-wave with a toy implementation.
- **More input formats.** **C-CDA** documents and **FHIR bundles** are the obvious next ingest paths beyond HL7v2; the mapping layer is structured so a second parser feeds the same relational/FHIR target.
- **Security & compliance.** No PHI is used — all data is synthetic and there are no live credentials or endpoints. A real deployment operates under **HIPAA** and **SOC 2**: encryption in transit and at rest, least-privilege access to PHI, audit logging, and no PHI in logs or URLs.

## Running it locally

```bash
cd pipeline
python3 transform.py          # regenerates site/data/*.json from data/*.hl7

cd ../site
python3 -m http.server 8000   # or any static file server
# open http://localhost:8000
```

The `sql/` queries are standard PostgreSQL and can be run against any Postgres load of the generated data; the logic mirrors `transform.py` exactly.

## Deploying to Vercel

The `site/` folder is a fully static site — no build command needed.

**Option A — GitHub import (recommended):**
1. Push this repo to GitHub.
2. In Vercel: **New Project → Import** the repo.
3. Set **Root Directory** to `site/`.
4. Framework preset: **Other** (no build command, no output directory override needed).
5. Deploy — Vercel gives you a `*.vercel.app` URL.

**Option B — Vercel CLI:**
```bash
npm i -g vercel
cd site
vercel --prod
```

## Project structure

```
zus-demo/
├── data/                    synthetic HL7v2 ADT feeds
│   ├── feed_athenahealth.hl7
│   └── feed_regional_hie.hl7
├── pipeline/
│   └── transform.py         parses HL7 → relational + FHIR R4, validates, dedupes, health metrics
├── sql/
│   ├── schema.sql           DDL for the mapped tables (enum CHECKs from the dictionary)
│   └── queries.sql          dedupe / validation / feed-health, warehouse-side
├── site/
│   ├── index.html
│   ├── style.css
│   ├── app.js
│   ├── transform.py         build-time copy, fetched for the in-browser (Pyodide) run
│   └── data/                generated JSON + copied raw feeds:
│                            condition.json, allergy_intolerance.json,
│                            validation_report.json, source_feeds.json,
│                            feed_*.hl7 (raw input, for the live run)
└── README.md
```
