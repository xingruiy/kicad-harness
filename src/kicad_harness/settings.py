"""Readable errors for project settings and spec files (kicad-harness.toml, placement and fp
compare YAML).  A setting this kicad-harness doesn't know is most often one a newer kicad-harness
wrote or documents, so the message names it, says which kicad-harness is running and how to
update it, and suggests the closest known name in case it is a typo."""
import difflib
import os
import subprocess
import typing

from pydantic import BaseModel, ValidationError


class SettingsError(ValueError):
    """A settings or spec file kicad-harness can't read; the message says what and how to fix."""


class UnsupportedSchema(SettingsError):
    """Settings of another schema_version than this kicad-harness reads; nothing was written."""


def validate(model, data, source):
    """model.model_validate(data), raising SettingsError with a readable message naming
    `source` (the file) instead of pydantic's report."""
    try:
        return model.model_validate(data)
    except ValidationError as e:
        raise SettingsError(explain(e, model, source)) from None


def checkout():
    """(root, 'hash date' of its commit or '') of the git checkout this runs from, or None."""
    pkg = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(pkg))           # src/kicad_harness -> checkout
    if not os.path.exists(os.path.join(root, '.git')):     # a file in a git worktree
        return None
    try:
        sha = subprocess.run(['git', '-C', root, 'log', '-1', '--format=%h %cs'],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        sha = ''
    return root, sha


def running():
    """The version of the running kicad-harness.  An editable install keeps the version of the
    day it was installed: once its checkout has moved on, the commit is named too."""
    from . import __version__
    sha = (checkout() or ('', ''))[1].partition(' ')[0]
    return __version__ if not sha or f'g{sha}' in __version__ else f'{__version__} (now at {sha})'


def install():
    """(version, how to update) of the running kicad-harness."""
    from . import __version__
    git = checkout()
    if git:
        root, sha = git
        version = f'{__version__} (checkout {root}' + (f', commit {sha})' if sha else ')')
        how = f'`git pull` in {root}, then `pip install -e {root}`'
    else:
        version = __version__
        how = '`pip install -U kicad-harness` (or pull and reinstall your checkout)'
    return version, how


def models_in(annotation):
    """The BaseModel classes inside a field annotation (Optional, list, dict ...)."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [m for a in typing.get_args(annotation) for m in models_in(a)]


def known_names(model, loc):
    """Field names of the model that holds loc[-1], following loc through nested models
    (list indexes and dict keys are skipped)."""
    candidates = [model]
    for part in loc[:-1]:
        nxt = []
        for m in candidates:
            f = m.model_fields.get(part) if isinstance(part, str) else None
            nxt += models_in(f.annotation) if f else [m]   # an index / key: same models
        candidates = nxt or candidates
    names = set()
    for m in candidates:
        for name, f in m.model_fields.items():
            names.add(f.alias or name)
    return sorted(names)


def explain(err, model, source):
    lines, unknown = [], False
    for e in err.errors():
        loc = tuple(e['loc'])
        where = '.'.join(str(x) for x in loc) or '(top level)'
        if e['type'] == 'extra_forbidden':
            unknown = True
            near = difflib.get_close_matches(str(loc[-1]), known_names(model, loc), n=1)
            hint = f'; did you mean {".".join(map(str, loc[:-1] + (near[0],)))}?' if near else ''
            lines.append(f'unknown setting {where} = {e["input"]!r}{hint}')
        else:
            got = f' (got {e["input"]!r})' if 'input' in e and not isinstance(
                e['input'], dict) else ''
            lines.append(f'{where}: {e["msg"]}{got}')
    head = f'{source}: ' + ('1 problem' if len(lines) == 1 else f'{len(lines)} problems')
    out = [head] + [f'  {x}' for x in lines]
    if unknown:
        version, how = install()
        out += [f'This is kicad-harness {version}; it does not know that setting.',
                'Either the file was written for a newer kicad-harness:',
                f'  update kicad-harness: {how}; then `kh agent install claude|codex`;',
                'or the name is misspelt: fix it in the file.']
    return '\n'.join(out)
