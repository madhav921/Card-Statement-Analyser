# StmtForge Production Architecture Blueprint

Date: 2026-05-24

This document defines a production-grade architecture for StmtForge as a privacy-first, local-first, open-source fintech tooling ecosystem.

## Objectives

- Transparent and auditable recommendation logic
- Public, versioned, community-maintained card rules
- Decoupled release cycles for engine and data
- Strong offline-first operation
- Deterministic explainability for user trust
- Scalable governance for long-term maintenance

## 1. Repository Architecture

### 1.1 Core Repositories

1. stmtforge-core
   - Scope: parsers, runtime pipeline, optimizer engine, CLI, local DB, dashboard
   - Ownership: core maintainers and runtime engineers
   - Release cadence: semantic versioning

2. stmtforge-cards-db
   - Scope: card rule YAMLs, point valuations, schemas, validation pipelines, release manifests
   - Ownership: data maintainers and domain reviewers
   - Release cadence: date-based snapshots

3. stmtforge-adapters (optional future)
   - Scope: optional integrations such as bank API adapters, Open Banking connectors
   - Ownership: integration maintainers
   - Release cadence: independent

4. stmtforge-private-overlays (optional private org repo)
   - Scope: enterprise-specific overrides, negotiated offers, private valuation layers
   - Ownership: private operators
   - Consumption: local overlay precedence over public rules

### 1.2 Why This Separation Matters

- Runtime safety: rule updates never require parser binary changes
- Velocity: card devaluation patches can ship same-day
- Trust: users can inspect data diffs independently from executable code
- Blast-radius control: parser bugs and rule bugs can be isolated
- Governance clarity: engine contributors and rule contributors have different review criteria

### 1.3 Core Package Module Boundaries

Proposed internal structure under src/stmtforge:

- cli/: argument parsing, command handlers, output formatters
- parsers/: bank parser implementations and extraction strategies
- pipeline/: orchestration, retry/fallback policy, event logging
- rules_client/: sync, cache, verification, compatibility checks
- suggestor/: reward engine, optimizer, explainability
- schema/: runtime DTOs for transactions, spend vectors, recommendations
- storage/: SQLite layer and migrations
- report/: HTML, JSON, CSV, and terminal exports
- doctor/: diagnostics and environment validation
- trust/: checksum/signature verification and provenance audit

Design rule: suggestor must not perform network I/O. rules_client must not perform reward calculations.

## 2. YAML Data Architecture

### 2.1 Canonical Rule Model

Each card file must include:

- identity: id, name, issuer, network
- cost: joining_fee, annual_fee, fee_waiver
- reward model: reward_currency, reward_unit_value, categories
- constraints: excluded_categories, caps, milestone definitions
- benefits: lounge, forex, surcharge flags, notes
- provenance: last_verified, source_url, optional source_documents
- metadata: schema_version, tags, lifecycle_status

### 2.2 Rule Representation

Required modeling support:

- category earn rates with optional cap_monthly_inr
- merchant_overrides per category
- milestone blocks with strict keys:
  - spend_threshold_inr
  - period_months
  - bonus_value_inr
- explicit exclusions for non-earning categories
- fee-waiver exclusions for threshold calculations

### 2.3 Dynamic and Temporary Offers

Use explicit time-bound offer blocks:

- offer_id
- valid_from, valid_to
- eligibility predicates
- override deltas (rate boost, cap changes, category adds)
- source_url for offer terms

Engine policy:

- expired offers are ignored
- overlapping offers resolve by deterministic priority order
- all applied offers are listed in explain output

### 2.4 Schema Evolution Strategy

- Schema major version in file metadata and release manifest
- Additive changes allowed in minor schema evolution
- Breaking field renames only in major schema increments
- Core runtime loads only known major schema versions

### 2.5 Validation Layers

1. Structural validation
   - JSON Schema draft 2020-12

2. Logical validation
   - Numeric bounds, required catch-all category, milestone key checks

3. Semantic validation
   - Sanity checks such as unrealistic earn rates and contradictory exclusions

4. Freshness validation
   - last_verified age thresholds (warn at 90 days, fail policy at 180+ days unless justified)

5. Conflict validation
   - duplicate card IDs, duplicate network variants, conflicting active offers

### 2.6 JSON Schema vs Pydantic vs Custom

Recommended hybrid:

- JSON Schema for repository CI and language-neutral validation
- Pydantic models in core runtime for strict typed loading
- Custom validators for domain semantics and anti-fraud checks

This provides portability, runtime type safety, and domain correctness.

## 3. Distribution Architecture

### 3.1 Local Storage Layout

Within the user project root:

- data/rules/active/             active snapshot
- data/rules/snapshots/          immutable local snapshots
- data/rules/cache/              downloaded artifacts before activation
- data/rules/manifest.json       activated snapshot metadata
- data/rules/audit.log           update and verification history

### 3.2 Initial Setup Flow

- pip install stmtforge
- stmtforge init
- stmtforge init clones the cards repo into data/cards-db and seeds data/cards/

Behavior:

- clone the cards repository locally
- copy the current rules snapshot into data/cards/
- keep the git checkout available for future local pulls

### 3.3 Update Flow

- git -C data/cards-db pull
- rerun stmtforge init to refresh the active snapshot
- keep the last copied data/cards/ snapshot for offline operation

### 3.4 Channels and Rollout

- stable: default production channel
- beta: opt-in early updates
- local: user-provided custom snapshot path or clone

### 3.5 Delta vs Full Updates

- Full snapshot is canonical for integrity and reproducibility
- Optional delta packages can optimize bandwidth later
- Client always reconstructs and verifies full post-update state hash before activation

### 3.6 Offline Guarantees

- Last good snapshot always retained
- Recommendation engine works with active snapshot even without network
- Update checks are optional, never mandatory for runtime use

## 4. CLI Architecture and UX

### 4.1 Product Positioning

CLI should remain:

- Primary interface for power users and automation
- Stable backend interface for desktop/dashboard wrappers
- Operational diagnostics and trust tooling surface

For mainstream users, dashboard can become primary visual interface, while CLI remains canonical control plane.

### 4.2 Command Topology

- stmtforge init
- stmtforge parse
- stmtforge run
- stmtforge suggest
- stmtforge optimize (alias or richer replacement)
- stmtforge explain
- stmtforge cards update
- stmtforge cards validate
- stmtforge cards pin
- stmtforge cards rollback
- stmtforge rules diff
- stmtforge db inspect
- stmtforge audit
- stmtforge doctor

### 4.3 Suggest vs Analyze vs Optimize

Recommendation:

- Keep stmtforge suggest for continuity
- Introduce stmtforge optimize as long-term primary command
- Make suggest a compatibility alias over optimize preset profile

Reason:

- optimize better communicates portfolio and simulation intent
- suggest is still accessible for early users

### 4.4 Explainability UX

Every recommendation should provide:

- per-category contribution
- cap impacts
- exclusions applied
- milestone assumptions
- fee-waiver assumptions
- rules snapshot version and card file hashes

Command pattern:

- stmtforge explain --card <id> --txn <id>
- stmtforge explain --portfolio

### 4.5 Output Formats

- Human terminal table (default)
- JSON for scripting
- CSV for spreadsheets
- HTML report with provenance footer

### 4.6 Diagnostics and Trust Commands

- stmtforge doctor
  - python env, parser dependencies, db health, rules compatibility

- stmtforge audit
  - rules snapshot provenance, last update checks, checksum status

- stmtforge rules diff
  - compare active snapshot vs candidate snapshot with impact summary

## 5. Versioning Strategy

### 5.1 Core Versioning

Core uses semantic versioning:

- MAJOR: breaking runtime or CLI contracts
- MINOR: backward-compatible features
- PATCH: bug fixes and non-breaking improvements

### 5.2 Cards DB Versioning

Date-based immutable snapshots:

- YYYY.MM.DD for stable
- YYYY.MM.DD-beta.N for beta

### 5.3 Compatibility Contract

Each cards-db release manifest includes:

- schema_version
- min_stmtforge_core
- optional max_stmtforge_core

Core must enforce compatibility before activation.

### 5.4 Deprecation and Migration

- announce deprecations in advance via changelog
- support previous major schema for bounded period
- include migration tool in core for local snapshot transformation where safe

## 6. Open Source Contribution Workflow

### 6.1 PR Flow for Cards DB

1. Fork and branch
2. Modify or add rule files
3. Run local validator
4. Open PR with source links and rationale
5. CI + reviewer gate
6. Merge and release pipeline

### 6.2 CI Gates for Cards DB

- schema validation
- logical and semantic checks
- stale-data checks
- duplicate card-id detection
- reward sanity checks
- manifest completeness checks

### 6.3 Malicious PR Protection

- branch protection and required reviews
- CODEOWNERS for critical paths
- no direct pushes to main
- deterministic validation scripts in repo
- optional signed commits for maintainers

### 6.4 Governance Model

- maintainers own merge/release permissions
- domain reviewers specialize by issuer/network
- transparent rejection reasons and dispute path via issues

## 7. Security and Trust Architecture

### 7.1 Integrity Verification

- signed tags for cards-db releases
- SHA-256 manifest for artifacts
- optional Sigstore/Cosign verification
- local activation only after hash and compatibility pass

### 7.2 Supply Chain Safety

- pin network endpoints for release fetch
- verify artifact hash before extract
- never execute code from cards-db artifacts
- parse YAML with safe loaders only

### 7.3 Parser Safety

- strict file size/time limits for PDF parsing
- sandbox risky parser paths where feasible
- avoid unsafe shell invocation patterns

### 7.4 Transparency UX

Expose in CLI and reports:

- active rules version
- source URLs used by top recommended cards
- diff of changed rules between snapshots
- confidence and assumption disclosures

## 8. Scaling and Future-Proofing (3-5 Years)

### 8.1 Data Scale

Design for:

- hundreds of cards and thousands of rule variants
- issuer family inheritance templates
- variant overlays by region/network and campaign windows

### 8.2 Rule Engine Evolution

Move toward a declarative rule AST:

- condition blocks
- reward actions
- cap actions
- eligibility constraints

This enables robust testing, simulation, and future UI tooling.

### 8.3 Multi-Interface Future

- CLI remains control plane
- Dashboard becomes mainstream UX
- Optional desktop wrapper can call local CLI APIs
- Optional mobile companion can consume exported snapshots and reports

### 8.4 Optional Cloud Sync

Keep cloud strictly optional and user-controlled:

- encrypted profile sync
- no transaction upload by default
- local remains full-featured without cloud

### 8.5 AI Agent Integrations

- provide safe read-only APIs for recommendations and explanation artifacts
- keep optimizer deterministic and non-LLM-dependent
- allow LLM only for narrative summaries, never final numeric logic

## 9. Final Recommended Architecture

### 9.1 Final Repository Split

- stmtforge-core: runtime, parsers, optimizer, CLI, UI
- stmtforge-cards-db: public rules and release artifacts
- optional adapters/private overlays for advanced integration tiers

### 9.2 Final Update Lifecycle

- user initializes local project
- cards update downloads signed snapshot
- checksum and compatibility verification
- atomic snapshot activation
- immutable rollback available

### 9.3 Final Validation Pipeline

- structural schema validation
- logical and semantic checks
- stale data and duplicate checks
- release manifest generation with checksums
- signed release publication

### 9.4 Final Trust Model

- deterministic rule engine
- transparent public rules and diffs
- explicit provenance in outputs
- no silent remote execution

### 9.5 Final CLI Strategy

- retain suggest as compatibility command
- evolve optimize and explain as primary decision tooling
- strengthen doctor, audit, rules diff, cards lifecycle commands

### 9.6 Recommended Technology Stack

- Core runtime: Python 3.11+
- Rule schemas: JSON Schema draft 2020-12
- Runtime models: Pydantic v2
- Validation CI: GitHub Actions + custom semantic validators
- Integrity: SHA-256 manifests + signed tags (Sigstore/Cosign optional)
- Local storage: SQLite + filesystem snapshot cache

## Immediate Next Milestones

1. Implement rules_client module in core for snapshot sync/pin/rollback.
2. Add cards update, cards pin, rules diff CLI commands.
3. Wire manifest compatibility check into CardDB loader path.
4. Publish first signed stable snapshot from stmtforge-cards-db.
5. Add explain provenance footer to CLI and HTML report outputs.
