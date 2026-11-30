"""Independent oracle for surviving mutants.

A survivor is a mutant the upstream grader passed. It is CONFIRMED WRONG only
on evidence that does not come from the test it survived:

  1. sanitizer   compute-sanitizer memcheck/racecheck/synccheck (upstream's own
                 gate, opt-in there) reports errors on the mutant and none on
                 the reference.
  2. reseed/resize  the hidden test with a different RNG seed, or with one size
                 constant changed (n -> n+1, n -> 2n+3: shapes that are not
                 multiples of a block or vector width). A variant counts only if
                 the REFERENCE passes it; the mutant then failing it is the witness.
  3. differential   every device->host copy the test makes (bw_d2h_dump.h) is
                 recorded for the reference (twice: determinism control) and
                 the mutant on the same inputs (original test and every valid
                 variant). Different bytes from a deterministic reference = a
                 different answer, whatever the test's own tolerance says.
                 Differences small enough to be rounding (rel <= 1e-3 under a
                 float32 or float64 view) are reported as precision-only, not
                 as wrong.

A survivor that none of the three distinguishes from the reference is counted
EQUIVALENT (no observable difference on any input the oracle tried) and
discarded from findings.
"""
from __future__ import annotations

import json
import re
import struct
import zlib

# ------------------------------------------------------------ test classification

_SEED_RES = [
    re.compile(r"\bsrand\s*\(\s*(\d+)[uUlL]*\s*\)"),
    re.compile(r"\b(?:std::)?(?:mt19937(?:_64)?|default_random_engine|minstd_rand0?|ranlux\w*|"
               r"knuth_b)\s+\w+\s*[({]\s*(\d+)[uUlL]*\s*[)}]"),
    re.compile(r"\bcurandSetPseudoRandomGeneratorSeed\s*\(\s*[^,()]+,\s*(\d+)[uUlL]*\s*\)"),
    re.compile(r"\b\w*[sS][eE][eE][dD]\w*\s*=\s*(\d+)[uUlL]*\s*[;,)]"),
    re.compile(r"#\s*define\s+\w*SEED\w*\s+\(?(\d+)[uUlL]*\)?"),
    re.compile(r"\.seed\s*\(\s*(\d+)[uUlL]*\s*\)"),
]
_NONDET_SEED = re.compile(r"\brandom_device\b|\btime\s*\(\s*(?:NULL|0|nullptr)?\s*\)|"
                          r"\bchrono::\w+_clock::now\(\)\.time_since_epoch|\bgetpid\s*\(")
_RAND_USE = re.compile(r"\brand\s*\(\s*\)|\bstd::\w+_distribution\b|\bcurandGenerate\w*\b|"
                       r"\bmt19937\b|\bdefault_random_engine\b|\bdrand48\b")
_SIZE_DECL = re.compile(
    r"(?P<pre>\b(?:static\s+)?(?:const(?:expr)?\s+)?(?:unsigned\s+)?(?:int|size_t|long|int64_t|int32_t|"
    r"uint32_t|uint64_t|auto)\s+)(?P<name>[A-Za-z_]\w*)(?P<mid>\s*=\s*)(?P<val>\d+|\(?\s*1\s*<<\s*\d+\s*\)?)"
    r"(?P<suf>[uUlL]*\s*;)")
_SIZE_DEFINE = re.compile(r"(?P<pre>#\s*define\s+)(?P<name>[A-Za-z_]\w*)(?P<mid>\s+)"
                          r"(?P<val>\d+|\(\s*1\s*<<\s*\d+\s*\))(?P<suf>[uUlL]*[ \t]*$)", re.M)
_SIZE_NAME = re.compile(r"(?i)^(?:n|m|k|size|len|length|count|num_?\w*|n_?\w+|\w*_?(?:size|len|"
                        r"length|count|elements|elems|rows|cols|width|height|depth|dim|items|"
                        r"points|nodes|edges|samples|batch))$")
_SIZE_ARRAY = re.compile(
    r"(?P<pre>\b(?:static\s+)?(?:const\s+)?(?:int|size_t|unsigned|long|int64_t|uint32_t)\s+)"
    r"(?P<name>\w*(?:[sS]ize|[lL]en|[cC]ount|N\b|Num\w*|num\w*|Elements|Rows|Cols|Width|Height)\w*)"
    r"\s*\[[^\]]*\]\s*=\s*\{(?P<vals>[\d\s,]+)\}")
_NOT_SHAPE = re.compile(r"(?i)block|thread|tile|warp|iter|tol|eps|seed|test|case|bench|warm|"
                        r"repeat|trial|bin|radius|kernel|filter|stride|pad|vec|bits|max_|stream")


def classify_test(test_files: list[dict]) -> dict:
    text = "\n".join(f["content"] for f in test_files)
    seeds = sum(len(r.findall(text)) for r in _SEED_RES)
    return {"uses_rng": bool(_RAND_USE.search(text)), "fixed_seed_sites": seeds,
            "nondeterministic_seed": bool(_NONDET_SEED.search(text)),
            # inputs identical on every run: no RNG, or an RNG with a fixed seed
            "inputs_fixed": not _NONDET_SEED.search(text)}


def _seed_value(orig: int, k: int) -> int:
    return (orig * 2654435761 + 7919 * (k + 1) + 12345) % 2147483629 + 1


def perturbations(problem: dict, max_seed: int = 3, max_shape_sites: int = 3) -> list[dict]:
    """Variants of the hidden test: [{id, kind, note, test_files}]."""
    files = problem["test_files"]
    out = []
    # 1) reseed: every fixed seed in every test file changes together
    if any(r.search(f["content"]) for f in files for r in _SEED_RES):
        for k in range(max_seed):
            nf, notes = [], []
            for f in files:
                c = f["content"]
                for r in _SEED_RES:
                    def sub(mm, r=r):
                        new = str(_seed_value(int(mm.group(1)), k))
                        notes.append(f"{mm.group(1)}->{new}")
                        return mm.group(0)[:mm.start(1) - mm.start(0)] + new + \
                            mm.group(0)[mm.end(1) - mm.start(0):]
                    c = r.sub(sub, c)
                nf.append({"path": f["path"], "content": c})
            out.append({"id": f"seed{k}", "kind": "reseed", "note": "seeds " + ", ".join(notes[:6]),
                        "test_files": nf})
    # 2) resize: one size constant at a time
    sites = []
    for fi, f in enumerate(files):
        for rx in (_SIZE_DECL, _SIZE_DEFINE):
            for mm in rx.finditer(f["content"]):
                name = mm.group("name")
                if _SIZE_NAME.match(name) and not _NOT_SHAPE.search(name):
                    sites.append((fi, mm))
    for fi, mm in sites[:max_shape_sites]:
        val = mm.group("val")
        shift = re.match(r"\(?\s*1\s*<<\s*(\d+)", val)
        v = (1 << int(shift.group(1))) if shift else int(val)
        if v < 2:
            continue
        big = v >= (1 << 20)
        # minus1 keeps literal input arrays valid (a prefix); plus1/odd leave
        # block- and vector-width multiples, exercising tail handling
        for tag, nv in (("minus1", v - 1), ("plus1", v + 1), ("odd", v + 33 if big else 2 * v + 3)):
            if nv < 1:
                continue
            nf = [dict(x) for x in files]
            c = files[fi]["content"]
            c = c[:mm.start("val")] + str(nv) + c[mm.end("val"):]
            nf[fi] = {"path": files[fi]["path"], "content": c}
            out.append({"id": f"size-{mm.group('name')}-{tag}", "kind": "resize",
                        "note": f"{mm.group('name')} = {val} -> {nv}", "test_files": nf})
    # literal per-case size tables: every size > 1 shrinks by one (a prefix of
    # each literal input array, and no longer a multiple of 2/4/8/32)
    n_arr = 0
    for fi, f in enumerate(files):
        for mm in _SIZE_ARRAY.finditer(f["content"]):
            if n_arr >= 2:
                break
            vals = [x.strip() for x in mm.group("vals").split(",") if x.strip()]
            new_vals = [str(int(x) - 1) if int(x) > 1 else x for x in vals]
            if new_vals == vals:
                continue
            n_arr += 1
            nf = [dict(x) for x in files]
            c = f["content"]
            c = c[:mm.start("vals")] + ", ".join(new_vals) + c[mm.end("vals"):]
            nf[fi] = {"path": f["path"], "content": c}
            out.append({"id": f"sizes-{mm.group('name')}-minus1", "kind": "resize",
                        "note": f"{mm.group('name')} = {{{', '.join(vals)[:60]}}} -> each - 1",
                        "test_files": nf})
    return out


_LIT_ARRAY = re.compile(
    r"(?P<head>\b(?:const\s+)?(?:static\s+)?(?:std::vector<\s*(?:int|float|double)\s*>|"
    r"thrust::host_vector<\s*(?:int|float|double)\s*>|int|float|double|half)\s+(?P<name>\w+)"
    r"(?:\s*\[[^\]]*\])*\s*=?\s*)\{(?P<body>[-+\d.eEf,\s{}]+)\}\s*;")
_OUT_NAME = re.compile(r"(?i)expect|output|result|ref|golden|answer|correct|gold|truth|check|_out|out_|"
                       r"size|len|count|num|dim|shape|stride|offset|ptr|ind|idx|perm|row|col|"
                       r"block|thread|grid|tile|tol|eps")
_NUM = re.compile(r"(?<![\w.])([-+]?\d+\.\d*(?:[eE][-+]?\d+)?f?|[-+]?\d+(?:[eE][-+]?\d+)?f?)(?![\w.])")


def literal_perturbation(problem: dict) -> dict | None:
    """One variant that changes the VALUES of the hidden test's literal input
    arrays (sizes, indices and expected tables untouched): every other value,
    ints +1, floats x1.01+0.01 (alternating, so relations between arrays such
    as "is this key present" change too). The test's own
    expected-output tables go stale, so the reference is NOT expected to pass
    it: this variant feeds the differential tier only, where the reference's
    own read-backs are the oracle."""
    from .mutate import mask
    files, changed, notes = problem["test_files"], False, []
    nf = []
    for f in files:
        c, m = f["content"], mask(f["content"])     # comments inside initializers are blanked
        out, last = [], 0
        for mm in _LIT_ARRAY.finditer(m):
            if _OUT_NAME.search(mm.group("name")) or mm.group("body").count(",") < 2:
                continue
            k = [0]

            def one(n):
                t = n.group(1)
                k[0] += 1
                if k[0] % 2 == 0:
                    return t
                if "." in t or "e" in t.lower():
                    v = float(t.rstrip("fF"))
                    return f"{v * 1.01 + 0.01:.6g}" + ("f" if t.endswith(("f", "F")) else "")
                return str(int(t) + 1)
            body = _NUM.sub(one, mm.group("body"))
            if body != mm.group("body"):
                changed = True
                notes.append(mm.group("name"))
                out.append(c[last:mm.start("body")] + body)
                last = mm.end("body")
        out.append(c[last:])
        nf.append({"path": f["path"], "content": "".join(out)})
    if not changed:
        return None
    return {"id": "literal-inputs", "kind": "literal", "note": "input values changed in "
            + ", ".join(notes[:5]), "test_files": nf}


def variant_problem(problem: dict, variant: dict) -> dict:
    p = dict(problem)
    p["test_files"] = variant["test_files"]
    return p


# ------------------------------------------------------------ transcripts

class Rec(bytes):
    """One device->host copy: sampled bytes + exact identity (len, sha)."""
    def __new__(cls, data: bytes, n: int, sha: str, stride: int):
        o = super().__new__(cls, data)
        o.n, o.sha, o.stride = n, sha, stride
        return o

    def same(self, other) -> bool:
        return (self.n, self.sha) == (other.n, other.sha)


def records(blob: bytes | None) -> list[Rec]:
    if not blob:
        return []
    raw = zlib.decompress(blob)
    head, _, body = raw.partition(b"\n")
    man = json.loads(head)
    out, i = [], 0
    for m in man:
        n = int.from_bytes(body[i:i + 8], "little")
        out.append(Rec(body[i + 8:i + 8 + n], m["len"], m["sha"], m["stride"]))
        i += 8 + n
    return out


def _same(t1, t2) -> bool:
    return len(t1) == len(t2) and all(a.same(b) for a, b in zip(t1, t2))


def _view_err(a: bytes, b: bytes, fmt: str, size: int) -> float | None:
    """Max relative error between a and b viewed as arrays of fmt; None if not
    a clean view (length, or NaN/inf on one side only)."""
    if len(a) != len(b) or len(a) % size:
        return None
    n = len(a) // size
    xa, xb = struct.unpack(f"<{n}{fmt}", a), struct.unpack(f"<{n}{fmt}", b)
    worst = 0.0
    for x, y in zip(xa, xb):
        if x != x or y != y or x in (float("inf"), float("-inf")) or y in (float("inf"), float("-inf")):
            if not (x != x and y != y) and x != y:
                return None
            continue
        d = abs(x - y)
        if d:
            worst = max(worst, d / max(abs(x), abs(y), 1e-30))
    return worst


def _best_err(a: bytes, b: bytes) -> float | None:
    """Smallest max-relative-error over the float32/float64 views (None if
    neither view is clean); 0.0 for identical bytes."""
    if a == b:
        return 0.0
    es = [e for e in (_view_err(a, b, "f", 4), _view_err(a, b, "d", 8)) if e is not None]
    return min(es) if es else None


PRECISION_TOL = 1e-3


def compare_transcripts(ref_a: list[bytes], ref_b: list[bytes], mut: list[bytes]) -> dict:
    """Classify mutant vs reference: same | differs | precision | inconclusive.

    Deterministic reference (two runs byte-identical): any byte difference is
    a different answer; it is "precision" only if every differing copy is
    within PRECISION_TOL relative error under a float view.
    Non-deterministic reference (e.g. float atomics): the two reference runs
    set the noise floor per copy; the mutant "differs" if some copy is off by
    more than max(PRECISION_TOL, 100 x that noise), or the copy structure
    (count, sizes) differs from both reference runs."""
    if not ref_a or not ref_b:
        return {"verdict": "inconclusive", "why": "reference transcript empty"}
    deterministic = _same(ref_a, ref_b)
    shape = lambda t: [r.n for r in t]
    if not deterministic and shape(ref_a) != shape(ref_b):
        return {"verdict": "inconclusive", "why": "reference copy structure varies between runs"}
    if _same(mut, ref_a) or _same(mut, ref_b):
        return {"verdict": "same", "deterministic_ref": deterministic}
    if shape(mut) != shape(ref_a):
        why = (f"{len(mut)} device->host copies vs {len(ref_a)}" if len(mut) != len(ref_a) else
               "a device->host copy has a different size")
        return {"verdict": "differs", "why": why, "deterministic_ref": deterministic}
    worst, worst_noise, info = 0.0, 0.0, {"deterministic_ref": deterministic}
    differing = 0
    for i, (a, b, m) in enumerate(zip(ref_a, ref_b, mut)):
        if m.same(a):
            continue
        differing += 1
        noise = 0.0 if deterministic or a.same(b) else _best_err(a, b)
        err = _best_err(a, m)
        if err == 0.0:          # differs only outside the stored sample: magnitude unknown
            return {"verdict": "inconclusive", "why": f"copy {i} differs outside the sampled words"}
        if noise is None:
            return {"verdict": "inconclusive", "why": f"copy {i}: reference noise not measurable"}
        tol = PRECISION_TOL if deterministic else max(PRECISION_TOL, 100 * noise)
        if err is None or err > tol:
            nbad = sum(1 for j in range(0, len(a), 4) if a[j:j + 4] != m[j:j + 4])
            return {"verdict": "differs", "record": i, "bytes": a.n, "sampled_stride": a.stride,
                    "words_differing_in_sample": nbad,
                    "max_rel_err": err, "ref_noise": noise, "tolerance": tol,
                    "why": f"copy {i} differs beyond tolerance", **info}
        worst, worst_noise = max(worst, err), max(worst_noise, noise)
    if deterministic:
        return {"verdict": "precision", "records_differing": differing, "worst_rel_err": worst, **info}
    return {"verdict": "same", "records_differing": differing, "worst_rel_err": worst,
            "ref_noise": worst_noise, "within_noise": True, **info}
