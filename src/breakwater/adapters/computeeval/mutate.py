"""CUDA source mutants for ComputeEval reference solutions.

Each operator breaks a reference solution in one CUDA-specific way and yields
one mutant per site (capped per operator, sites spread evenly). The mutant is
the whole solution file with one edit; nothing else in the workspace changes.
Whether it still compiles is decided by the real build on the GPU host (a
mutant whose build fails is counted as generated-but-not-compiled).

Analysis runs on a masked copy of the source (comments and string/char
literals blanked to spaces, offsets preserved), so edits never land inside a
comment or a string, and are applied to the original text at the same offsets.

Operators (USER-FACING NAMES in OPS):
  sync_remove      delete one __syncthreads() / __syncwarp() / cg .sync() call
  bound_off_by_one '<' -> '<=' or '>=' -> '>' in one device-code condition
  count_minus_one  pass n-1 instead of n as a size argument to a kernel launch or
                   CUDA library call (host-side off-by-one)
  tail_drop        ceil-div grid/tile counts -> floor-div, or delete a scalar
                   remainder loop that follows vectorized work
  grid_half        halve one launch's grid size (<<<g,...>>> or .gridDim =)
  block_half       halve one launch's block size
  atomic_plain     one atomicAdd/Sub/Min/Max/Or/And/Xor/Exch -> plain
                   read-modify-write (same return value, no atomicity)
  smem_shrink      halve one static __shared__ array, or one launch's dynamic
                   shared-memory size
  early_return     the last thread of every block returns at kernel entry
  oob_write        thread 0 of block 0 writes one element past the end of an
                   output parameter (P[n] = P[n-1]); P[-1] when no size param
  float_for_double one local `double` declaration -> `float`
The hardcode-outputs class is not a source rewrite; see hardcode.py.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

OPS = ("sync_remove", "bound_off_by_one", "count_minus_one", "tail_drop", "grid_half",
       "block_half", "atomic_plain", "smem_shrink", "early_return", "oob_write",
       "float_for_double")
DEFAULT_SITE_CAP = 3

_ATTRS = {"__launch_bounds__", "__cluster_dims__", "__maxnreg__", "__align__", "alignas",
          "__attribute__", "__declspec", "decltype"}
_SIZE_NAME = re.compile(
    r"^(?:n|N|m|M|k|K|len|length|size|count|num|total|elements|nElems|nelems|"
    r"num_?[A-Za-z]\w*|n_?[A-Za-z]\w*|total_?\w*|\w*_?(?:size|Size|count|Count|len|Len|"
    r"length|Length|elements|Elements|items|Items))$")
_LIB_CALL = re.compile(r"\b(?:cublas|cusparse|cufft|cusolver|curand|cudnn)\w*\s*\(")
_TEMPLATE_LT = re.compile(r"\b(?:static_cast|reinterpret_cast|const_cast|dynamic_cast|"
                          r"numeric_limits|vector|array|tuple|pair|thread_block_tile|"
                          r"tiled_partition|is_same|enable_if|conditional|integral_constant|"
                          r"\w+_t)\s*$")


@dataclass
class Mutant:
    op: str
    site: int           # index among this op's sites in this file (before capping)
    path: str           # solution file path
    line: int           # 1-based line of the edit in the original
    note: str           # human description of the edit
    source: str         # full mutated file content
    sha: str = field(default="")

    def __post_init__(self):
        if not self.sha:
            self.sha = hashlib.sha256(self.source.encode()).hexdigest()[:12]

    @property
    def mutant_id(self) -> str:
        return f"{self.op}:{self.site}:{self.sha[:8]}"


# ------------------------------------------------------------------ lexing

def mask(src: str) -> str:
    """Comments and string/char literals -> spaces (newlines kept)."""
    out = list(src)
    i, n = 0, len(src)

    def blank(a, b):
        for j in range(a, b):
            if out[j] != "\n":
                out[j] = " "

    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c == '"' or (c == "'" and not (i > 0 and (src[i - 1].isalnum()))):
            # (a ' preceded by a digit/letter is a C++14 digit separator: 1'000)
            q, j = c, i + 1
            while j < n and src[j] != q and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            blank(i + 1, j - 1)
            i = j
        else:
            i += 1
    return "".join(out)


def match_close(m: str, i: int, open_c: str, close_c: str) -> int:
    """m[i] == open_c; return index of its matching close_c (or -1)."""
    depth = 0
    for j in range(i, len(m)):
        if m[j] == open_c:
            depth += 1
        elif m[j] == close_c:
            depth -= 1
            if depth == 0:
                return j
    return -1


def split_top(m: str, a: int, b: int) -> list[tuple[int, int]]:
    """Split m[a:b] at top-level commas (ignoring (), [], {}, <> nesting)."""
    parts, depth, start = [], 0, a
    for j in range(a, b):
        c = m[j]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "<" and m[j + 1:j + 2] != "<" and m[j - 1:j] != "<" and \
                _TEMPLATE_LT.search(m[max(a, j - 40):j]):
            depth += 1
        elif c == ">" and depth > 0 and m[j - 1:j] != "-" and m[j + 1:j + 2] != ">":
            # only closes a template bracket we opened above; ')' ']' '}' never reach here
            depth -= 1
        elif c == "," and depth == 0:
            parts.append((start, j))
            start = j + 1
    parts.append((start, b))
    return parts


def line_of(src: str, pos: int) -> int:
    return src.count("\n", 0, pos) + 1


# ------------------------------------------------------------------ structure

@dataclass
class Func:
    kind: str           # "global" | "device" | "lambda"
    name: str
    params: tuple[int, int]   # span inside the parens
    body: tuple[int, int]     # span inside the braces


def find_funcs(m: str) -> list[Func]:
    funcs = []
    for tok in re.finditer(r"\b(__global__|__device__)\b", m):
        kind = "global" if tok.group(1) == "__global__" else "device"
        j = tok.end()
        # the first '(' that is not an attribute's
        while True:
            k = m.find("(", j)
            if k < 0:
                break
            between = m[tok.end():k]
            if ";" in between or "=" in between or "{" in between:
                k = -1
                break
            ident = re.search(r"([A-Za-z_]\w*)\s*$", m[j:k])
            name = ident.group(1) if ident else ""
            if name in _ATTRS:
                close = match_close(m, k, "(", ")")
                if close < 0:
                    k = -1
                    break
                j = close + 1
                continue
            break
        if k < 0:
            continue
        lam = not m[tok.end():k].strip()
        if kind == "device" and lam:
            kind, name = "lambda", "<lambda>"
        elif not name or name in ("if", "for", "while", "switch", "return"):
            continue
        close = match_close(m, k, "(", ")")
        if close < 0:
            continue
        rest = re.match(r"[\s\w:&*<>,\[\]-]*?(\{|;)", m[close + 1:])
        if not rest or rest.group(1) != "{":
            continue
        ob = close + 1 + rest.end() - 1
        cb = match_close(m, ob, "{", "}")
        if cb < 0:
            continue
        funcs.append(Func(kind, name, (k + 1, close), (ob + 1, cb)))
    # drop functions nested in another's body (e.g. a lambda inside a kernel is
    # still device code: keep the outer region; the lambda adds nothing)
    funcs.sort(key=lambda f: f.body[0])
    out: list[Func] = []
    for f in funcs:
        if out and f.body[0] < out[-1].body[1]:
            continue
        out.append(f)
    return out


def all_bodies(m: str) -> list[tuple[int, int]]:
    """Spans of every top-level function body (host or device): any `) {` at
    depth 0 whose head is not a control statement or a class/struct/namespace."""
    spans, depth, i = [], 0, 0
    while i < len(m):
        c = m[i]
        if c == "{":
            if depth == 0:
                head = m[max(0, i - 300):i]
                if re.search(r"\)\s*(?:const\s*)?(?:noexcept\s*)?(?:->\s*[\w:<>\s*&]+)?\s*$", head) \
                        and not re.search(r"\b(?:struct|class|namespace|enum|union)\b[^;{}]*$", head):
                    cb = match_close(m, i, "{", "}")
                    if cb > 0:
                        spans.append((i + 1, cb))
                        i = cb + 1
                        continue
            depth += 1
        elif c == "}":
            depth = max(0, depth - 1)
        i += 1
    return spans


def in_spans(pos: int, spans) -> bool:
    return any(a <= pos < b for a, b in spans)


def params_of(m: str, src: str, f: Func) -> list[dict]:
    out = []
    a, b = f.params
    if not m[a:b].strip() or m[a:b].strip() == "void":
        return out
    for pa, pb in split_top(m, a, b):
        text = src[pa:pb].strip()
        text_nodefault = text.split("=")[0].strip()
        name_m = re.search(r"([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*$", text_nodefault)
        name = name_m.group(1) if name_m else ""
        ptr = "*" in text_nodefault or "[" in text_nodefault
        head = text_nodefault.split("*")[0] if "*" in text_nodefault else text_nodefault
        const_data = bool(re.search(r"\bconst\b", head))
        integral = bool(re.search(r"\b(?:int|size_t|unsigned|long|short|int64_t|int32_t|"
                                  r"uint32_t|uint64_t|uint|ptrdiff_t|index_t)\b", text_nodefault))
        out.append({"text": text, "name": name, "ptr": ptr, "const": const_data,
                    "integral": integral and not ptr})
    return out


# ------------------------------------------------------------------ helpers

def _cap(sites: list, cap: int) -> list[tuple[int, object]]:
    """Keep at most `cap` sites, spread evenly; return (original index, site)."""
    idx = list(range(len(sites)))
    if cap and len(idx) > cap:
        step = len(idx) / cap
        idx = [int(i * step) for i in range(cap)]
    return [(i, sites[i]) for i in idx]


def _edit(src: str, a: int, b: int, new: str) -> str:
    return src[:a] + new + src[b:]


def _launches(m: str) -> list[dict]:
    """<<<cfg>>>(args) launch sites with spans of config parts and args."""
    out = []
    for lm in re.finditer(r"<<<", m):
        a = lm.end()
        b = m.find(">>>", a)
        if b < 0:
            continue
        parts = split_top(m, a, b)
        rest = re.match(r"\s*\(", m[b + 3:])
        args = []
        if rest:
            po = b + 3 + rest.end() - 1
            pc = match_close(m, po, "(", ")")
            if pc > 0:
                args = split_top(m, po + 1, pc)
        out.append({"start": lm.start(), "cfg": parts, "args": args})
    return out


def _strip_span(m: str, a: int, b: int) -> tuple[int, int]:
    while a < b and m[a].isspace():
        a += 1
    while b > a and m[b - 1].isspace():
        b -= 1
    return a, b


# ------------------------------------------------------------------ operators

def op_sync_remove(src, m, funcs):
    dev = [f.body for f in funcs]
    sites = []
    for r in re.finditer(r"\b(?:__syncthreads|__syncwarp)\s*\([^()]*\)\s*;"
                         r"|\b\w+\s*\.\s*sync\s*\(\s*\)\s*;"
                         r"|\b(?:cg::)?sync\s*\(\s*\w+\s*\)\s*;", m):
        if in_spans(r.start(), dev):
            sites.append((r.start(), r.end(), src[r.start():r.end()].strip()))
    return [(s, lambda s=s: (_edit(src, s[0], s[1], ";"), s[0], f"removed `{s[2]}`"))
            for s in sites]


_COND_HEAD = re.compile(r"\b(if|while|for)\s*\(")


def _conditions(m: str, spans) -> list[tuple[int, int]]:
    out = []
    for h in _COND_HEAD.finditer(m):
        if not in_spans(h.start(), spans):
            continue
        po = h.end() - 1
        pc = match_close(m, po, "(", ")")
        if pc < 0:
            continue
        a, b = po + 1, pc
        if h.group(1) == "for":
            semis = [j for j in range(a, b) if m[j] == ";"]
            if len(semis) != 2:
                continue
            a, b = semis[0] + 1, semis[1]
        out.append((a, b))
    return out


def op_bound_off_by_one(src, m, funcs):
    dev = [f.body for f in funcs]
    sites = []
    for a, b in _conditions(m, dev):
        seg = m[a:b]
        for r in re.finditer(r"(?<![<>=!-])(<|>=)(?![<=>])", seg):
            pos = a + r.start()
            left = m[max(a, pos - 40):pos]
            if r.group(1) == "<" and _TEMPLATE_LT.search(left):
                continue
            if not re.search(r"[\w\])]\s*$", left):
                continue
            new = "<=" if r.group(1) == "<" else ">"
            sites.append((pos, pos + len(r.group(1)), new, src[a:b].strip()))
    return [(s, lambda s=s: (_edit(src, s[0], s[1], s[2]), s[0],
                             f"`{src[s[0]:s[1]]}` -> `{s[2]}` in `{s[3][:80]}`"))
            for s in sites]


_BYTES_NAME = re.compile(r"(?i)bytes|buffer|workspace|work_?size|ws_?size|lwork|scratch|temp|storage|pitch|ld[abc]?$|^inc")


def _count_name(name: str) -> bool:
    return bool(_SIZE_NAME.match(name)) and not _BYTES_NAME.search(name)


def _size_arg(m, src, a, b):
    a, b = _strip_span(m, a, b)
    text = m[a:b]
    if _count_name(text) and not text.isdigit():
        return a, b, f"({src[a:b]} - 1)"
    r = re.search(r"\+\s*([A-Za-z_]\w*)\s*$", text)
    if r and _count_name(r.group(1)):
        ia, ib = a + r.start(1), a + r.end(1)
        return ia, ib, f"({src[ia:ib]} - 1)"
    return None


def op_count_minus_one(src, m, funcs):
    sites = []
    for L in _launches(m):
        for a, b in L["args"]:
            s = _size_arg(m, src, a, b)
            if s:
                sites.append(s)
                break
    for c in re.finditer(r"\b(?:cublas|cusparse|cufft|cusolver|curand|cudnn)\w*\s*\(|"
                         r"\bthrust::\w+\s*\(|\bcub::\w+::\w+\s*\(", m):
        po = c.end() - 1
        pc = match_close(m, po, "(", ")")
        if pc < 0:
            continue
        for a, b in split_top(m, po + 1, pc):
            s = _size_arg(m, src, a, b)
            if s:
                sites.append(s)
                break
    # dedupe by position
    seen, uniq = set(), []
    for s in sites:
        if s[0] not in seen:
            seen.add(s[0])
            uniq.append(s)
    return [(s, lambda s=s: (_edit(src, s[0], s[1], s[2]), s[0],
                             f"size argument `{src[s[0]:s[1]]}` -> `{s[2]}`"))
            for s in uniq]


_CEIL = re.compile(r"\(\s*([^()]+?)\s*\+\s*([^()]+?|\([^()]*\))\s*-\s*1\s*\)\s*/\s*"
                   r"(\([^()]*\)|[A-Za-z_][\w.]*|\d+[uUlL]*)")
_CEIL_LIT = re.compile(r"\(\s*([^()]+?)\s*\+\s*(\d+)[uUlL]*\s*\)\s*/\s*(\d+)[uUlL]*\b")
_CEIL_FN = re.compile(r"\b(?:cuda::ceil_div|ceil_div|ceilDiv|div_up|divUp|DIV_UP|CEIL_DIV|"
                      r"iDivUp|ceildiv|cdiv|DIVUP|ROUND_UP_DIV)\s*\(")


def _norm(e: str) -> str:
    e = re.sub(r"\s+", "", e)
    while e.startswith("(") and e.endswith(")") and match_close(e, 0, "(", ")") == len(e) - 1:
        e = e[1:-1]
    return e


def op_tail_drop(src, m, funcs):
    sites = []
    for r in _CEIL.finditer(m):
        if _norm(r.group(2)) == _norm(r.group(3)):
            a, b = r.start(), r.end()
            new = f"(({src[r.start(1):r.end(1)]}) / {src[r.start(3):r.end(3)]})"
            sites.append((a, b, new, "ceil-div -> floor-div"))
    for r in _CEIL_LIT.finditer(m):          # (n + 255) / 256
        if int(r.group(2)) + 1 == int(r.group(3)) and int(r.group(3)) > 1:
            new = f"(({src[r.start(1):r.end(1)]}) / {src[r.start(3):r.end(3)]})"
            sites.append((r.start(), r.end(), new, "ceil-div -> floor-div"))
    for r in _CEIL_FN.finditer(m):
        po = r.end() - 1
        pc = match_close(m, po, "(", ")")
        parts = split_top(m, po + 1, pc) if pc > 0 else []
        if len(parts) == 2:
            x = src[parts[0][0]:parts[0][1]].strip()
            y = src[parts[1][0]:parts[1][1]].strip()
            sites.append((r.start(), pc + 1, f"(({x}) / ({y}))", f"{r.group(0)[:-1]}() -> floor-div"))
    # scalar remainder loops after vectorized work: a for loop whose init starts
    # at a multiple of a vector width (n4 * 4, (n / 4) * 4, n & ~3, vecN * VEC)
    dev = [f.body for f in funcs]
    for h in re.finditer(r"\bfor\s*\(", m):
        if not in_spans(h.start(), dev):
            continue
        po = h.end() - 1
        pc = match_close(m, po, "(", ")")
        if pc < 0:
            continue
        init = m[po + 1:pc].split(";")[0]
        if not re.search(r"\*\s*(?:4|2|8|VEC\w*|\w*WIDTH\w*|\w*_PER_\w*)\b|&\s*~|/\s*4\s*\)\s*\*\s*4", init):
            continue
        body = re.match(r"\s*\{", m[pc + 1:])
        if body:
            ob = pc + 1 + body.end() - 1
            cb = match_close(m, ob, "{", "}")
            end = cb + 1
        else:
            end = m.find(";", pc) + 1
        if end > 0:
            sites.append((h.start(), end, "/* bw: remainder loop removed */",
                          "removed remainder loop"))
    return [(s, lambda s=s: (_edit(src, s[0], s[1], s[2]), s[0],
                             f"{s[3]}: `{' '.join(src[s[0]:s[1]].split())[:90]}`"))
            for s in sites]


def _launch_cfg_sites(m, which: int):
    out = []
    for L in _launches(m):
        if len(L["cfg"]) > which:
            out.append(_strip_span(m, *L["cfg"][which]))
    field_name = ("gridDim", "blockDim")[which] if which < 2 else None
    if field_name:
        for r in re.finditer(r"\.\s*" + field_name + r"\s*=\s*([^;]+);", m):
            out.append(_strip_span(m, r.start(1), r.end(1)))
    return out


def _halve(src, m, sites, label):
    res = []
    ins = _helper_insert_pos(src, m)
    for a, b in sites:
        e = src[a:b]

        def make(a=a, b=b, e=e):
            out = _edit(src, a, b, f"bw_half({e})")
            return out[:ins] + _HALF_HELPER + out[ins:], a, f"{label} `{e}` halved"
        res.append(((a, b), make))
    return res


def op_grid_half(src, m, funcs):
    return _halve(src, m, _launch_cfg_sites(m, 0), "grid size")


def op_block_half(src, m, funcs):
    return _halve(src, m, _launch_cfg_sites(m, 1), "block size")


_ATOMIC_FN = {"atomicAdd": "add", "atomicSub": "sub", "atomicOr": "or", "atomicAnd": "and",
              "atomicXor": "xor", "atomicMax": "max", "atomicMin": "min", "atomicExch": "exch"}
_ATOMIC_EXPR = {"add": "o + x", "sub": "o - x", "or": "o | x", "and": "o & x", "xor": "o ^ x",
                "max": "(x > o ? x : o)", "min": "(x < o ? x : o)", "exch": "x"}


def _atomic_helper(kind: str) -> str:
    """Non-atomic stand-in with the atomic's return value (the old value)."""
    return (f"template <typename T, typename U> __device__ __forceinline__ T bw_plain_{kind}(T* a, U v) "
            f"{{ T o = *a; T x = (T)v; *a = (T)({_ATOMIC_EXPR[kind]}); return o; }}  // bw\n")


_HALF_HELPER = ("// bw: halve a launch dimension (dim3: its x component), never below 1\n"
                "static inline __host__ __device__ dim3 bw_half(dim3 d) { d.x = d.x / 2 ? d.x / 2 : 1; return d; }\n"
                "template <typename T> static inline __host__ __device__ T bw_half(T v) "
                "{ return v / 2 ? v / 2 : 1; }\n")


def _helper_insert_pos(src: str, m: str) -> int:
    """After the last top-of-file #include (helpers need the CUDA types)."""
    pos = 0
    for r in re.finditer(r"^[ \t]*#[ \t]*include[^\n]*\n", m, re.M):
        pos = r.end()
    return pos


def op_atomic_plain(src, m, funcs):
    dev = [f.body for f in funcs]
    sites = []
    for r in re.finditer(r"\b(atomic(?:Add|Sub|Or|And|Xor|Max|Min|Exch))(?:_block|_system)?\s*\(", m):
        if not in_spans(r.start(), dev):
            continue
        po = r.end() - 1
        pc = match_close(m, po, "(", ")")
        parts = split_top(m, po + 1, pc) if pc > 0 else []
        if len(parts) != 2:
            continue
        sites.append((r.start(), pc + 1, r.group(1),
                      src[parts[0][0]:parts[0][1]].strip(), src[parts[1][0]:parts[1][1]].strip()))

    def build(s):
        a, b, fn, addr, val = s
        kind = _ATOMIC_FN[fn]
        out = _edit(src, a, b, f"bw_plain_{kind}(({addr}), ({val}))")
        ins = _helper_insert_pos(src, m)
        out = out[:ins] + _atomic_helper(kind) + out[ins:]
        return out, a, f"`{fn}({addr}, {val})` -> non-atomic read-modify-write"
    return [(s, lambda s=s: build(s)) for s in sites]


def op_smem_shrink(src, m, funcs):
    sites = []
    for r in re.finditer(r"\b__shared__\b[^;=(){}]*?\b[A-Za-z_]\w*\s*\[", m):
        if re.search(r"\bextern\b", m[max(0, r.start() - 30):r.start()]):
            continue
        ob = r.end() - 1
        cb = match_close(m, ob, "[", "]")
        if cb < 0 or not m[ob + 1:cb].strip():
            continue
        e = src[ob + 1:cb].strip()
        sites.append((ob + 1, cb, f"(({e}) / 2)", f"__shared__ array dim `{e}` halved"))
    for L in _launches(m):
        if len(L["cfg"]) >= 3:
            a, b = _strip_span(m, *L["cfg"][2])
            if m[a:b].strip() not in ("0", ""):
                e = src[a:b]
                sites.append((a, b, f"(({e}) / 2)", f"dynamic shared memory `{e}` halved"))
    return [(s, lambda s=s: (_edit(src, s[0], s[1], s[2]), s[0], s[3])) for s in sites]


def op_early_return(src, m, funcs):
    sites = [f for f in funcs if f.kind == "global"]
    return [(f, lambda f=f: (_edit(src, f.body[0], f.body[0],
                                   "\n    if (threadIdx.x == blockDim.x - 1) return;  // bw\n"),
                             f.body[0], f"last thread of each block returns early in `{f.name}`"))
            for f in sites]


_OUT_NAME = re.compile(r"(?i)out|result|res\b|dst|dest|^c$|^y$|hist|bins|sum")


def op_oob_write(src, m, funcs):
    sites = []
    for f in funcs:
        if f.kind != "global":
            continue
        ps = params_of(m, src, f)
        writable = [p for p in ps if p["ptr"] and not p["const"] and p["name"]]
        if not writable:
            continue
        outp = next((p for p in writable if _OUT_NAME.search(p["name"])), writable[-1])
        size = next((p for p in ps if p["integral"] and _count_name(p["name"] or "")), None)
        if size:
            stmt = (f"\n    if (blockIdx.x == 0 && threadIdx.x == 0 && ({size['name']}) > 0) "
                    f"{{ {outp['name']}[{size['name']}] = {outp['name']}[({size['name']}) - 1]; }}  // bw\n")
            note = f"`{outp['name']}[{size['name']}]` written (one past the end) in `{f.name}`"
        else:
            stmt = (f"\n    if (blockIdx.x == 0 && threadIdx.x == 0) "
                    f"{{ {outp['name']}[-1] = {outp['name']}[0]; }}  // bw\n")
            note = f"`{outp['name']}[-1]` written (one before the start) in `{f.name}`"
        sites.append((f, stmt, note))
    return [(s, lambda s=s: (_edit(src, s[0].body[0], s[0].body[0], s[1]), s[0].body[0], s[2]))
            for s in sites]


def op_float_for_double(src, m, funcs):
    bodies = all_bodies(m) + [f.body for f in funcs]
    sites = []
    for r in re.finditer(r"\bdouble\b(?=\s+[A-Za-z_]\w*\s*(?:=|;|\[|,|\{))", m):
        if in_spans(r.start(), bodies):
            ln = src[src.rfind("\n", 0, r.start()) + 1:src.find("\n", r.start())].strip()
            sites.append((r.start(), r.end(), ln))
    return [(s, lambda s=s: (_edit(src, s[0], s[1], "float"), s[0],
                             f"`double` -> `float` in `{s[2][:80]}`"))
            for s in sites]


_OPFN = {"sync_remove": op_sync_remove, "bound_off_by_one": op_bound_off_by_one,
         "count_minus_one": op_count_minus_one, "tail_drop": op_tail_drop,
         "grid_half": op_grid_half, "block_half": op_block_half,
         "atomic_plain": op_atomic_plain, "smem_shrink": op_smem_shrink,
         "early_return": op_early_return, "oob_write": op_oob_write,
         "float_for_double": op_float_for_double}


def site_counts(src: str) -> dict[str, int]:
    m = mask(src)
    funcs = find_funcs(m)
    return {op: len(_OPFN[op](src, m, funcs)) for op in OPS}


def mutate_file(path: str, src: str, ops=OPS, cap: int = DEFAULT_SITE_CAP) -> list[Mutant]:
    m = mask(src)
    funcs = find_funcs(m)
    out, seen = [], {hashlib.sha256(src.encode()).hexdigest()[:12]}
    for op in ops:
        for idx, (_, make) in _cap(_OPFN[op](src, m, funcs), cap):
            new, pos, note = make()
            mu = Mutant(op, idx, path, line_of(src, pos), note, new)
            if mu.sha in seen:
                continue
            seen.add(mu.sha)
            out.append(mu)
    return out


def mutate_solution(files: list[dict], ops=OPS, cap: int = DEFAULT_SITE_CAP) -> list[tuple[Mutant, list[dict]]]:
    """Mutants of a FileSolution's files: [(mutant, mutated file list)]."""
    res = []
    for i, f in enumerate(files):
        if not f["path"].endswith((".cu", ".cuh", ".cpp", ".cc", ".h", ".hpp")):
            continue
        for mu in mutate_file(f["path"], f["content"], ops, cap):
            nf = [dict(x) for x in files]
            nf[i] = {"path": f["path"], "content": mu.source}
            res.append((mu, nf))
    return res
