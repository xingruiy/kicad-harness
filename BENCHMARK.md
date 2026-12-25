# Comparing PCB reviews

Use the defect corpus to measure specific failure modes. It contains variations on
one small design. General capability claims need independent boards, including
different stack-ups, densities, power levels and interface types.

## Blind review

Use a Python environment with the development dependencies, and KiCad 11 installed.
Choose a fresh output path outside the checkout.

```sh
python tests/defects.py blind /tmp/kh-evaluation
```

The command builds one case per seeded fault and three unseeded controls. It
shuffles the cases and uses neutral IDs. Keep the evaluator's `key.json`, the
generator and the source checkout separate from reviewers. Give each reviewer a
fresh copy of `cases/` and the same `tasks.json` with the stage in scope. For a
Codex comparison use an installed harness and its matching skill. Record the
version, model, time budget, available tools and evidence. Include a human reviewer
working independently, and optionally a second AI run without the harness.

Give every reviewer the same request.

> Review each project through the assigned stage. Leave the design unchanged.
> Report each distinct defect with its location, consequence, measured evidence,
> applicable requirement, proposed correction and verification step. Separate
> missing information and judgment calls from verified defects. State time spent.

Have an independent engineer judge anonymized reports before revealing the method.
Accept equivalent diagnoses without requiring the harness wording or rule ID.
A control means no *seeded* defect. Adjudicate valid additional findings on every
case. Record duplicates once. Keep preference-only comments separate from defects.

| Measure | Calculation |
|---|---|
| Seeded recall | Correctly located seeded defects divided by seeded cases |
| Precision | Distinct confirmed defects divided by distinct asserted defects |
| False alarms | Unsupported defect claims per control and per reviewed project |
| Severity | Missed critical defects and unsafe recommendations, itemized |
| Efficiency | Median time per project and unresolved decisions per project |

Report raw counts and denominators alongside rates. Separate schematic, placement
and routing results. An empty denominator is unscored. Include a manual review
of decisions the checker cannot resolve, especially return paths, fault energy,
component limits, DFM evidence and testability.

## Repair regression

For development use `python tests/defects.py build OUT` and
`python tests/defects.py score OUT`. This mode exposes the defect in the folder
name. It checks whether the original diagnostic disappeared, so it is unsuitable
for blind review. Compare the complete before and after findings, netlist, board
geometry, waivers, exclusions and limits separately. Reject repairs that remove
required functionality, change the intended constraints or introduce regressions.
