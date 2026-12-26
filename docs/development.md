# Development

Read [CONTRIBUTING.md](../CONTRIBUTING.md) before you open a pull request.

```sh
pip install -e '.[dev]'
ruff check . && pytest              # unit tests, no KiCad needed
pytest -m kicad                     # integration tests, on the KiCad 11 `kh doctor` finds
```

The integration tests fail without KiCad 11, rather than skip. Some compare footprints with
KiCad's libraries, so open KiCad 11 once before the first run: it sets up its library tables.

CI runs the unit tests on Python 3.10–3.13, and the integration tests on Ubuntu with the KiCad
nightly, until there is a stable KiCad 11 to pin. Four jobs share the integration tests
(`pytest -m kicad --shard 0/4` is the first one's part), and `kicad-complete` fails if a test is
skipped or a suite is missing. They run weekly too, as the nightly changes. For a `v*` tag the release workflow runs
the CI suite on the tagged commit before publishing to PyPI.
