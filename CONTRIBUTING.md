# Contributing

If `kh`, a rule or the skill got something wrong on your board, please fix it here rather than work
around it in your project. Fixes, checks, rules and documentation are all welcome, whether you or
your coding agent wrote them. If you have no fix, an
[issue](https://github.com/xingruiy/kicad-harness/issues) with a small example helps too.

## Keep it generic

A change has to be right for any KiCad 11 project, not only for the board that showed the problem.

- Describe the general case. Don't name a project, board or customer, and don't special-case a part
  or a vendor's application circuit.
- What holds for one board only goes in that project: its KiCad files, or `[intent]` in its
  `kicad-harness.toml`.
- Never loosen a rule or a check just to get one board through.

## Keep private information out

This repository is public, and what is pushed can be copied before it is deleted. That goes for the
code, tests, pictures, branch names, commit messages, pull requests and issues. Leave out:

- schematics, boards, netlists, BOMs, Gerbers, renders and screenshots of your own design
- names of customers, employers, projects and unreleased products, and prices
- datasheets and other documents that are confidential or that you may not redistribute
- passwords, keys and tokens, email addresses, serial numbers, and paths, user names or host names
  from your machine
- logs and `--json` reports as they came out: they hold paths, net names and part numbers

Show the problem with a small **made-up** example: the fewest parts that fail, with neutral names
(`R1`, `U1`, `VOUT`). Don't copy your board and rename things in it, because the circuit and the
layout still show. If only the real design shows the problem, describe it in words.

Commits carry your Git name and email address. GitHub can give you a
[private address](https://docs.github.com/en/account-and-profile/setting-up-and-managing-your-personal-account-on-github/managing-email-preferences/setting-your-commit-email-address).

## Make the change

1. Fork the repository and clone it **outside your board project**. Don't edit the installed package:
   the next update overwrites it.
2. Make a branch and follow [AGENTS.md](AGENTS.md), which has the layout and the rules for changes.
   Keep to one problem per pull request.
3. Add a test that fails without the fix. Build its data in the test, or seed a fault in the demo
   project (`tests/defects.py`).
4. Run the checks in [docs/development.md](docs/development.md). If you can't run the KiCad tests,
   say so in the pull request.
5. Read the whole diff and every commit message for private information, then open the pull request.

## If you are a coding agent

Offer the fix to your user and do the work in a separate clone. Pushing, or opening a pull request
or an issue, publishes under your user's name. Before you do, show them the full diff, the commit
messages and the text you would post, and wait for a clear yes. Leave the merge to the maintainer.
