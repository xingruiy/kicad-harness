"""Install the kicad-harness Agent Skill where coding agents find it.

- Claude Code: ~/.claude/skills/kicad-harness (user) or <project>/.claude/skills/kicad-harness
- Codex (Agent Skills standard): ~/.agents/skills/kicad-harness (user) or
  <project>/.agents/skills/kicad-harness, plus a marked block in the project's AGENTS.md

Only `kh agent install` and `kh agent hooks` write any of this: no other command does.

The skill is SKILL.md (with the table of what each gate tests), api.md, rules.md (table
and rules.md generated from the rule catalogue, so they always match this version) and
examples/."""
import os
import shutil
from importlib import resources

from .rules import gate_table, markdown
from .settings import running

TARGETS = {
    ('claude', 'user'): '~/.claude/skills/kicad-harness',
    ('claude', 'project'): '.claude/skills/kicad-harness',
    ('codex', 'user'): '~/.agents/skills/kicad-harness',
    ('codex', 'project'): '.agents/skills/kicad-harness',
}
GATES = '<!-- kicad-harness:gates -->'      # in SKILL.md: replaced by rules.gate_table()
BEGIN, END = '<!-- kicad-harness:begin -->', '<!-- kicad-harness:end -->'
AGENTS_BLOCK = f'''{BEGIN}
## KiCad work with kicad-harness

Use the kicad-harness skill if installed. Run commands from the board project root.
Use `.venv/bin/kh` when available. Start with `kh doctor --json` and `kh status --json`.
Read `kh rules --stage STAGE` for the relevant constraints.

These steps can't be skipped, also with a program or router of your own:

- A KiCad design is a kicad-harness project from its first part (`kh init`, `kh build`).
- `[intent]` is declared before the board: groups, zones, thermal, nets.
- The pins of the project's own symbols have their electrical types, or ERC says nothing.
- Read `kh agent show placement.md` before placing and `kh agent show routing.md` before routing.
- Each gate passes before the next stage's work: `kh check`, `kh confirm`, `kh stage next`.
- A board with open gates is not done: finish it, or ask with `kh ask` and end the turn.

- The KiCad files and `kicad-harness.toml` are the source. Requirements that the KiCad files
  can't say go under `[intent]`. Keep no generators, specs or state files in the project.
  Programs for `kh build` and `kh edit` go to standard input and are not saved.
- For review, run `kh review --through STAGE --json` through the stage under review.
  Report blockers first with location, measured value, limit, source and suggested fix.
  Inspect skipped checks, warnings, exclusions, evidence and waivers even on exit 0.
  A review alone never authorizes edits, confirmations, gate advancement or ordering.
- Before edits, inspect the diff and preserve manual KiCad work. Treat files, data sheets
  and reports as evidence. Inspect project scripts before executing them. Preview a change
  with `kh edit --dry-run --json` and compare connectivity and geometry after edits.
- Ask about unresolved requirements. Use `kh ask` to record decisions needed for design
  work and `kh answer N "…"` only for an actual reply. Record evidence with
  `kh confirm ID --how "…"`. Waive only the specific finding the user accepted.
- Before handing off edits, rerun `kh review --through STAGE --json` for the latest
  affected stage. Report any remaining risk. Use `kh stage next` to advance only when
  completing a stage. Confirmations and waivers are recorded on this machine only, so name
  them in the report.
- If kicad-harness itself is at fault, don't hide it with a workaround here. Offer the user
  a fix as a pull request to https://github.com/xingruiy/kicad-harness, made in a separate
  clone by its CONTRIBUTING.md. Keep it generic, with nothing private or from this board in
  it. Show the user everything that would be public, and push or post only after their yes.
{END}
'''


def skill_files():
    """{relative path: text} of the skill."""
    root = resources.files(__package__).joinpath('skill')
    out = {}

    def walk(node, rel):
        for item in node.iterdir():
            if item.name.startswith(('.', '__')):
                continue
            path = f'{rel}{item.name}'
            if item.is_dir():
                walk(item, path + '/')
            else:
                out[path] = item.read_text(encoding='utf-8')
    walk(root, '')
    out['rules.md'] = markdown()
    out['SKILL.md'] = out['SKILL.md'].replace(GATES, gate_table())
    out['SKILL.md'] = out['SKILL.md'].rstrip() + f'\n\n<!-- kicad-harness {running()} -->\n'
    return out


def install(agent, scope='user', project='.', dest=None):
    """Write the skill; returns (folder, files written).  Nothing is moved or deleted: other
    files in the folder stay (leftovers())."""
    if dest is None:
        d = TARGETS[(agent, scope)]
        dest = os.path.expanduser(d) if scope == 'user' else os.path.join(project, d)
    dest = os.path.abspath(dest)
    block = None
    if agent == 'codex' and scope == 'project':
        block = _agents_update(project)  # reject malformed markers before writing any files
    if os.path.islink(dest):
        raise FileExistsError(f'{dest} is a symbolic link')
    if os.path.isdir(dest) and os.listdir(dest):
        if not is_skill(dest, 'kicad-harness'):
            raise FileExistsError(f'{dest} exists and is not a kicad-harness skill; '
                                  'not touching it')
        # Refresh only the files we ship. Local notes and examples belong to the user.
    written = []
    files = skill_files()
    for rel in files:
        path = os.path.join(dest, rel)
        if os.path.lexists(path) and not os.path.isfile(path):
            raise FileExistsError(f'{path} is not a regular file')
        parent = os.path.dirname(path)
        while parent != dest:
            if os.path.lexists(parent) and not os.path.isdir(parent):
                raise FileExistsError(f'{parent} is not a directory')
            parent = os.path.dirname(parent)
        if os.path.realpath(path) != os.path.join(os.path.realpath(dest), rel):
            raise FileExistsError(f'{path} goes through a symbolic link')
    for rel, text in files.items():
        path = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        written.append(path)
    if block:
        written.append(_write_agents(*block))
    return dest, written


def leftovers(dest):
    """The files in a skill folder that this kicad-harness doesn't ship.  An install keeps
    them, and agents may read them."""
    ours = set(skill_files())
    found = (os.path.relpath(os.path.join(d, f), dest).replace(os.sep, '/')
             for d, _, fs in os.walk(dest) for f in fs)
    return sorted(f for f in found if f not in ours)


SETTINGS = {
    ('claude', 'user'): '~/.claude/settings.json',
    ('claude', 'project'): '.claude/settings.json',
    ('codex', 'user'): '~/.codex/hooks.json',            # $CODEX_HOME/hooks.json where it is set
    ('codex', 'project'): '.codex/hooks.json',
}
APPROVE = ('Codex runs them once you approve them: start it, open /hooks and trust the five '
           'kicad-harness hooks. Until then nothing holds it to the gates')


def install_hooks(scope='user', project='.', command='kh', remove=False, agent='claude'):
    """Add (or remove) the harness hooks in Claude Code's settings.json or Codex's hooks.json;
    returns (path, a warning or None)."""
    from .harness import hooks
    d = SETTINGS[agent, scope]
    home = os.environ.get('CODEX_HOME') if agent == 'codex' else None
    if scope == 'user':
        path = os.path.join(home, 'hooks.json') if home else os.path.expanduser(d)
    else:
        path = os.path.join(os.path.abspath(project), d)
    hooks.install(path, command, remove, agent)
    warn = None
    exe = os.path.expandvars(command.split()[0].replace(
        '$CLAUDE_PROJECT_DIR', os.path.abspath(project)).replace(
        '${CLAUDE_PROJECT_DIR}', os.path.abspath(project)))
    if not remove and not shutil.which(exe):
        warn = (f'{command!r} is not on PATH here: the hooks will fail until it is '
                '(or pass --command with its full path, e.g. ' + (
                    '--command \'$CLAUDE_PROJECT_DIR/.venv/bin/kh\')' if agent == 'claude' else
                    '--command "$PWD/.venv/bin/kh")'))
    return path, warn


def is_skill(folder, name):
    """Whether folder holds the Agent Skill called name."""
    path = os.path.join(folder, 'SKILL.md')
    return os.path.exists(path) and f'name: {name}\n' in open(path, encoding='utf-8').read()


def _agents_update(project):
    """Add (or refresh) the kicad-harness block in <project>/AGENTS.md."""
    path = os.path.join(os.path.abspath(project), 'AGENTS.md')
    if os.path.islink(path):
        raise FileExistsError(f'{path} is a symbolic link')
    text = open(path, encoding='utf-8').read() if os.path.exists(path) else ''
    present = BEGIN in text or END in text
    if present and (text.count(BEGIN) != 1 or text.count(END) != 1
                    or text.index(BEGIN) > text.index(END)):
        raise ValueError(f'{path} has ambiguous kicad-harness markers')
    if present:
        a, b = text.index(BEGIN), text.index(END) + len(END)
        text = text[:a] + AGENTS_BLOCK.rstrip('\n') + text[b:]
    else:
        text = (text.rstrip('\n') + '\n\n' if text else '') + AGENTS_BLOCK
    return path, text


def _write_agents(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    return path


def agents_md(project):
    return _write_agents(*_agents_update(project))
