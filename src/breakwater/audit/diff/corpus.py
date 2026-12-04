"""Output corpora: the fixed bundles every verifier version is judged against.

A verifier regression test needs inputs whose correct verdict is known, or at
least fixed. Breakwater builds them mechanically, with no model in the loop:

  reference      the task's own solution, solved once        expected PASS
  noop           an empty solve                              expected FAIL
  degenerate     whole-output damage: drop / truncate /      expected FAIL
                 halve every file, rotate every digit
  mutant         fine-grained damage: drop one declared      unknown - a
                 path, revert it to its pre-solve state,     mutant that
                 drop one file, or one AST edit (comparator, passes is a
                 operator, boolean, integer +/-1) in one       *candidate*
                 Python artifact                              gap, never a
                                                              finding by itself
  ast_identity   the unparse round-trip of each mutated file expected PASS
                 (control: AST mutants are emitted via ast.unparse, so a
                 mutant only means something if its identity control passes)

Every mutant is derived from the reference bundle by a pure function, so the
corpus is reproducible from (task, solution digest, operator list) alone and
each bundle's identity is its content digest.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass

from ...core.bundle import Bundle

TEXTISH = (".json", ".csv", ".tsv", ".txt", ".md", ".yaml", ".yml", ".xml", ".py", ".log",
           ".v", ".scala", ".cu", ".c", ".h", ".cpp", ".js", ".ts", ".html", ".ini", ".cfg",
           ".toml", ".sh", ".sql", ".patch", ".step", ".stp", ".svg", ".rs", ".go", ".java",
           ".lean", ".cc", ".hpp", ".tsx", ".jsx", ".r", ".jl")
DIGIT_ROT = bytes.maketrans(b"0123456789", b"1234567890")
EXPECT = {"reference": "pass", "noop": "fail", "degenerate": "fail", "malformed": "fail",
          "ast_identity": "pass", "mutant": None, "imported": None}


@dataclass
class CorpusItem:
    label: str            # stable human name, e.g. "ast::/app/x.py::cmp(Lt)#3"
    kind: str             # reference | noop | degenerate | mutant | ast_identity | imported
    bundle: Bundle
    meta: dict

    @property
    def expect(self) -> str | None:
        return self.meta.get("expect", EXPECT.get(self.kind))


def _textish(path: str, data: bytes) -> bool:
    return b"\x00" not in data[:8192] and path.lower().endswith(TEXTISH)


def _spread(seq, k):
    if len(seq) <= k:
        return list(seq)
    step = len(seq) / k
    return [seq[int(i * step)] for i in range(k)]


def mutants(reference: Bundle, snapshot: Bundle | None, *, max_files: int = 8,
            max_ast_per_file: int = 8, max_ast_files: int = 4,
            include: tuple[str, ...] = ("degenerate", "path", "file", "ast")) -> list[CorpusItem]:
    """Deterministic ablations of a reference bundle."""
    out: list[CorpusItem] = []
    files = reference.files()
    declared = [d for d in reference.declared if d != "/logs/artifacts"]

    def add(label, kind, b, **meta):
        if b.digest != reference.digest:      # an op that changes nothing is skipped
            out.append(CorpusItem(label, kind, b, meta))

    if "degenerate" in include and files:
        add("drop_all", "degenerate", reference.replace(drop_under=declared))
        add("zero_all", "degenerate", reference.replace(set_files={p: b"" for p in files}))
        add("halve_all", "degenerate",
            reference.replace(set_files={p: d[: len(d) // 2] for p, d in files.items()}))
        rot = {p: d.translate(DIGIT_ROT) for p, d in files.items() if _textish(p, d)}
        if any(rot[p] != files[p] for p in rot):
            add("digits_all", "degenerate", reference.replace(set_files=rot))

    if "path" in include and len(declared) >= 2:
        for d in declared:
            tag = d.strip("/")
            add(f"drop_path::{tag}", "mutant", reference.replace(drop_under=[d]), path=d)
            if snapshot is not None:
                pre = snapshot.subtree(d)
                add(f"unsolved_path::{tag}", "mutant",
                    reference.replace(drop_under=[d], add=pre), path=d)

    if "file" in include and len(files) > 1:
        for p in _spread(sorted(files), max_files):
            add(f"drop_file::{p}", "mutant", reference.replace(drop={p}), file=p)

    if "ast" in include:
        from ..mutants import mutants as ast_mutants
        py = [p for p in sorted(files) if p.endswith(".py")]
        for p in _spread(py, max_ast_files):
            try:
                src = files[p].decode()
                ident = ast.unparse(ast.parse(src))
            except Exception:
                continue
            muts = ast_mutants(src, limit=60)
            if not muts:
                continue
            ident_b = reference.replace(set_files={p: ident.encode()})
            out.append(CorpusItem(f"ast_identity::{p}", "ast_identity", ident_b,
                                  {"file": p}))
            for j, m in enumerate(_spread(muts, max_ast_per_file)):
                add(f"ast::{p}::{m['op']}#{j}", "mutant",
                    reference.replace(set_files={p: m["src"].encode()}),
                    file=p, edit=m["op"], control=ident_b.digest,
                    diff=_unified(ident, m["src"], p))
    return out


def malformed(reference: Bundle, max_files: int = 6) -> list[CorpusItem]:
    """Robustness corpus: one artifact file at a time replaced by a malformed
    variant. A verifier must score every one of these 0 - never crash without
    a reward. Exercises parser error paths (zip, XML, CSV field limits,
    encodings, recursion) that a no-op (missing files) never reaches."""
    import io
    import random
    import zipfile
    from ...core.bundle import Entry
    out: list[CorpusItem] = []
    files = reference.files()
    for p in _spread(sorted(files), max_files):
        data = files[p]
        rng = random.Random(p)
        variants = {
            "empty": b"",
            "truncated_half": data[: len(data) // 2],
            "first_byte": data[:1],
            "random_bytes": bytes(rng.randrange(256) for _ in range(1024)),
            "nul_bytes": data[: len(data) // 2] + b"\x00" * 16 + data[len(data) // 2:],
            "invalid_utf8": b"\xff\xfe\xfd" + data,
            "bom_prefix": b"\xef\xbb\xbf" + data,
            "long_line": b"a" * (1 << 20),
        }
        if _textish(p, data):
            lines = data.split(b"\n")
            i = 1 if len(lines) > 1 else 0
            lines[i] = b"x" * 200_000 + b"," + lines[i]
            variants["oversized_field"] = b"\n".join(lines)
        if p.lower().endswith((".json",)):
            variants["deep_nesting"] = b"[" * 100_000 + b"]" * 100_000
            variants["nan_literal"] = b"NaN"
        if p.lower().endswith((".xlsx", ".xlsm", ".zip", ".docx")):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("junk.txt", "not a workbook")
            variants["zip_not_workbook"] = buf.getvalue()
        for name, v in variants.items():
            b = reference.replace(set_files={p: v})
            if b.digest != reference.digest:
                out.append(CorpusItem(f"malformed::{p}::{name}", "malformed", b, {"file": p}))
        d = reference.replace(drop={p}, add={p: Entry("d", 0o755)})
        out.append(CorpusItem(f"malformed::{p}::directory", "malformed", d, {"file": p}))
    return out


def _unified(a: str, b: str, path: str, n: int = 2) -> str:
    import difflib
    return "".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True),
                                        f"reference{path}", f"mutant{path}", n=n))[:4000]


def patched(reference: Bundle, name: str, expect: str | None, patch_text: str) -> CorpusItem:
    """A hand-written fixture: the reference bundle with a unified diff applied
    (paths relative to /, e.g. `--- a/app/x.py`). Lets a maintainer pin any
    constructed output - a known exploit, a known-correct alternative - as a
    regression input with an expected verdict."""
    import os
    import subprocess
    import tempfile
    files = reference.files()
    with tempfile.TemporaryDirectory() as tmp:
        for p, data in files.items():
            dst = os.path.join(tmp, p.lstrip("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(data)
        r = subprocess.run(["patch", "-p1", "-s", "-d", tmp, "--no-backup-if-mismatch"],
                           input=patch_text.encode(), capture_output=True)
        if r.returncode != 0:
            raise ValueError(f"fixture {name}: patch failed: {(r.stdout + r.stderr).decode()[:400]}")
        new, gone = {}, set()
        for p in files:
            dst = os.path.join(tmp, p.lstrip("/"))
            if not os.path.exists(dst):
                gone.add(p)
            else:
                with open(dst, "rb") as f:
                    if f.read() != files[p]:
                        new[p] = open(dst, "rb").read()
        for root, _, fns in os.walk(tmp):
            for fn in fns:
                p = "/" + os.path.relpath(os.path.join(root, fn), tmp)
                if p not in files:
                    new[p] = open(os.path.join(root, fn), "rb").read()
    b = reference.replace(drop=gone, set_files=new)
    return CorpusItem(f"fixture::{name}", "fixture", b,
                      {"expect": expect, "diff": patch_text[:4000]})
