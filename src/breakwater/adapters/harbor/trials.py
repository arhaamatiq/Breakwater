"""Recorded runs of the official Harbor harness, as bundles and back.

A recorded trial directory (`harbor run`, `harbor trial download`) keeps its
artifacts at <trial>/artifacts/<path without the leading slash>.
"""
from __future__ import annotations

import json
import os
import shutil
import stat

from ...core.bundle import Bundle, Entry, _data_filter_mode, under


def from_harbor_trial(trial_dir: str, declared: list[str]) -> Bundle:
    """Bundle from a recorded Harbor trial directory (`harbor trial download`
    / a local `harbor run`): artifacts live at <trial>/artifacts/<path without
    leading slash>."""
    root = os.path.join(trial_dir, "artifacts")
    b = Bundle(declared=list(declared))
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            hp = os.path.join(dirpath, name)
            p = "/" + os.path.relpath(hp, root).replace(os.sep, "/")
            if not any(under(p, d) for d in declared):
                continue
            st = os.lstat(hp)
            if stat.S_ISLNK(st.st_mode):
                b.entries[p] = Entry("l", 0o777, target=os.readlink(hp))
            elif stat.S_ISDIR(st.st_mode):
                b.entries[p] = Entry("d", 0o755)
            elif stat.S_ISREG(st.st_mode):
                with open(hp, "rb") as f:
                    b.entries[p] = Entry("f", _data_filter_mode("f", st.st_mode), f.read())
    return b


def to_harbor_trial(bundle: Bundle, source_trial: str, dest: str) -> str:
    """Copy a recorded Harbor trial and swap its artifacts for this bundle's
    bytes, so `harbor trial regrade` judges exactly what Breakwater judged."""
    shutil.copytree(source_trial, dest, symlinks=True)
    art = os.path.join(dest, "artifacts")
    for d in bundle.declared:
        tgt = os.path.join(art, d.strip("/"))
        if os.path.isdir(tgt) and not os.path.islink(tgt):
            shutil.rmtree(tgt)
        elif os.path.lexists(tgt):
            os.remove(tgt)
    for p, e in sorted(bundle.entries.items()):
        hp = os.path.join(art, p.lstrip("/"))
        if e.kind == "d":
            os.makedirs(hp, exist_ok=True)
        elif e.kind == "l":
            os.makedirs(os.path.dirname(hp), exist_ok=True)
            os.symlink(e.target, hp)
        else:
            os.makedirs(os.path.dirname(hp), exist_ok=True)
            with open(hp, "wb") as f:
                f.write(e.data)
            os.chmod(hp, e.mode)
    for fn in ("result.json",):           # the regrade must not read the old verdict
        p = os.path.join(dest, fn)
        if os.path.exists(p):
            r = json.load(open(p))
            r["verifier_result"] = None
            json.dump(r, open(p, "w"))
    return dest
