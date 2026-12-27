# Engineering review roadmap

The first release should let a reviewer pick a design requirement and
answer four questions. What limit applies? Which operating cases were checked? How much
margin remains? What still needs a calculation, a measurement or an engineer's decision?

Keep the six existing stages. Introduce reporting first, then enforce a requirement only
when its applicability and failure conditions are defined. Keep prototype measurements
separate from the decision to fabricate a prototype.

## First release

The first release covers the following [operating limits](projects.md#operating-limits).

- [x] **1. Establish the baseline.** Both automated runs at `3073f87` with KiCad 11.0.0
  detected all 50 seeded faults. The three controls had no automated errors.
  Classifications matched across all 53 cases. This measures repeatability on the
  synthetic [review benchmark](../BENCHMARK.md). Independent expert review remains open.
- [x] **2. Report a thermal margin.** R3 reports [thermal margins](projects.md#reading-thermal-margins)
  in text and JSON. Reviewers can inspect assumptions and reasons for unevaluated cases.
  Existing R3 findings and gate decisions stay the same.
- [x] **3. Link requirements to evidence.** Optional `[[intent.requirements]]` entries
  identify each source, revision, case, scope, method and limit. Changes to these
  entries and load cases invalidate routing evidence. Existing projects can omit them.
- [x] **4. Enforce declared obligations.** R8 blocks routing on failed limits and
  missing evidence. [CLI tests](../tests/test_requirements.py) and
  [Codex hook tests](../tests/test_codex_hooks.py) exercise these decisions.
  Waivers and manual confirmations remain distinct from calculated results.
- [x] **5. Verify worst-case loaded voltage.** For one DC source and one load, R8
  checks the supply and return together with declared loss and uncertainty bounds.
  Tests compare both corners with a hand calculation to within 0.5 mV on synthetic
  copper. That tolerance belongs to the fixture. Validate real hardware separately.
  Retain S4 for startup, faults and transient behavior.

### R3 acceptance cases

| Synthetic case | Expected review result |
|---|---|
| Peak 72 °C, limit 80 °C | 8 °C remaining |
| Peak equals the limit | 0 °C remaining, preserve the existing limit comparison |
| Peak 80.1 °C, limit 80 °C | 0.1 °C over the limit, retain the R3 error |
| Estimate available, no limit | Show the estimate with no compliance verdict |
| Burst case | Show electrical results, explain why steady temperature is inapplicable |
| No load cases declared | Show skipped coverage and no calculated margin |
| Solver cannot connect a required path | Preserve the error and withhold the temperature verdict |

The [power tests](../tests/test_power.py) cover these cases. The
[review checklist](../src/kicad_harness/skill/review.md) distinguishes the simple track
and via estimate from the optional distributed DC solver. A project can set its own reserve.

## Subsequent milestones

After the first release, work on the following in dependency order. Each row can be
split into smaller changes using the same test and review process.

| Priority | Work and dependency | Acceptance test |
|---|---|---|
| P1 | Before placement, review architecture, rail budgets, package choices, enclosure limits, stack-up and supplier capabilities. Reuse the requirements model. | Flag an incompatible package, conflicting height limit and missing impedance basis before routing. Identify the unresolved trade-off for the reviewer. |
| P1 | Extend DC and thermal analysis to compare operating corners and cooling assumptions. Depends on the R3 report. | Changing one assumption reveals the limiting case and any lost margin. Unsupported transient behavior stays explicit. |
| P1 | Allow placement and routing trials on disposable copies using the existing edit and regression checks. Depends on pre-placement constraints. | Compare two candidates under identical limits. Reject a locked-item move or connectivity regression. Discarding a trial leaves the original files and approvals unchanged. |
| P1 | Map test access, assembly review and prototype checks to requirements. Export a test plan with expected ranges and unresolved risks. | Detect an inaccessible required test and a wrong assembly variant. A fabricated design can still have outstanding validation. |
| P2 | Import external circuit, signal-integrity and power-integrity results with model versions, settings and input fingerprints. | Reject stale or mismatched results. Report missing tools separately from electrical failures. |
| P2 | Compare bench measurements, manufacturing feedback and failure investigations across revisions. | Tie a failed measurement to its revision and requirement. A subsequent design change requires new evidence. |

## How to verify progress

For each change, use temporary projects and an isolated `KICAD_HARNESS_CACHE`. Keep KiCad
files and `kicad-harness.toml` authoritative. Keep approvals in the cache and exported
reports outside the project. Preserve existing CLI exit codes and JSON consumers. Follow
[the repository rules](../AGENTS.md) for schema changes, rule IDs and record migration.

Add a failing test first. Give each new checker a seeded defect and a clean control.
Run [the development checks](development.md) including KiCad 11 integration tests.
Verify that review leaves project files, answers and approvals unchanged.

At each release, rerun the baseline and compare raw counts of missed critical defects,
false alarms, unsupported approvals and time per review. Investigate every newly missed
critical defect before release. For claims about expert performance, use independent
boards, blinded adjudication and the same time budget for engineers and Codex with and
without the harness. Report physical validation separately from software test results.
