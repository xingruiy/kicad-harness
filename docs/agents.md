# Start with your agent

From the root of the board project:

```sh
kh agent install claude --project . --hooks   # Claude Code: the skill + the harness hooks
kh agent install codex --project . --hooks    # Codex: the skill, an AGENTS.md block + the hooks
kh doctor
kh status
```

Without `--project` the skill is installed for every project: in `~/.claude/skills/kicad-harness`
for Claude Code, in `~/.agents/skills/kicad-harness` for Codex. Start a new agent session in the
board project afterwards.

**The hooks hold the agent to the workflow.** Without them the skill is advice, and an agent in a
hurry may leave it out. With them it can't end a turn on a board with errors, or on one that went
past gates it never passed. After three tries it may stop, and you are told what is open.

**In Codex you approve them once.** Start Codex in the project, open `/hooks` and trust the five
kicad-harness hooks. Codex skips hooks nobody approved, and `kh` then says that nothing holds the
session to the gates. If a sandbox keeps `kh` from writing its records, Codex asks you to run that
command outside it. To cover every folder you work in, leave out `--project .`: the hooks then go to
`~/.codex/hooks.json`. Give `--command` the full path of `kh` when it is not on the PATH.

The hooks are a guard rail, not a lock. A program that writes to a board without its command naming
it goes unnoticed, or is only noted.

**Then just ask.** You don't need to learn the commands, the stages or the rules: the skill teaches
them to the agent, which runs `kh` for you. Say what you want in your own words:

> Design a small supply that takes 20 V from a USB-C charger and gives 5 V at 3 A on a screw terminal.

> Review this board before I order it. Don't change anything.

> Swap U3 for a part that's in stock, and check that everything still holds.

Your part is to answer its questions, accept or refuse the exceptions it brings you, and look at the
result before you order.

If kicad-harness itself gets something wrong, the agent offers to fix it for everyone with a pull
request. It should show you all that would become public and wait for your yes. See
[CONTRIBUTING.md](../CONTRIBUTING.md) for what to keep out.

For Codex, see its documentation of
[skills](https://developers.openai.com/codex/skills/),
[AGENTS.md](https://developers.openai.com/codex/guides/agents-md/) and
[hooks](https://developers.openai.com/codex/hooks).
