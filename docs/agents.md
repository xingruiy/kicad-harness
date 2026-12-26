# Start with your agent

From the root of the board project:

```sh
kh agent install claude --project . --hooks   # Claude Code: the skill + the harness hooks
kh agent install codex --project .            # Codex: the skill + an AGENTS.md block
kh doctor
kh status
```

Without `--project` the skill is installed for every project: in `~/.claude/skills/kicad-harness`
for Claude Code, in `~/.agents/skills/kicad-harness` for Codex. Start a new agent session in the
board project afterwards.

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
[skills](https://developers.openai.com/codex/skills/) and
[AGENTS.md](https://developers.openai.com/codex/guides/agents-md/).
