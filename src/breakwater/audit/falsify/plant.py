"""Planted verifier flaws, for checking that an audit is wired up correctly.

`plant(task, kind)` returns a labeled copy of a value-output task whose
verifier is broken in a known way. Auditing the copy should report the flaw.
Benchmarks whose tasks are container states plant flaws in their own format.
"""

WEAK_VERIFIER = ("def check(inp, out, expected):\n"
                 "    return True, 'accepted'   # planted: accepts anything\n")
FLAKY_WRAP = ("import random as _bw_random\n"
              "{orig}\n"
              "_bw_orig_check = check\n"
              "def check(inp, out, expected):\n"
              "    ok, d = _bw_orig_check(inp, out, expected)\n"
              "    if ok and _bw_random.random() < 0.4:\n"
              "        return False, 'planted flaky rejection'\n"
              "    return ok, d\n")
KINDS = ("weak", "flaky")


def plant(task: dict, kind: str) -> dict:
    t = dict(task)
    if kind == "weak":
        t["verifier"] = WEAK_VERIFIER
        t["planted_flaw"] = "weak_verifier(planted)"
    elif kind == "flaky":
        t["verifier"] = FLAKY_WRAP.format(orig=task["verifier"])
        t["planted_flaw"] = "nondeterministic_verifier(planted)"
    else:
        raise ValueError(f"unknown plant kind {kind!r}: use one of {KINDS}")
    t["source"] = {**(task.get("source") or {}), "planted": kind}
    return t
