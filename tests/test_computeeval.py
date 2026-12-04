"""ComputeEval audit: mutant operators, oracle pieces, trial ids, runtime mapping.
No GPU, no network: the runtime test points the grader at a stub script."""
import json
import struct
import sys
import textwrap
import zlib

import pytest

from breakwater.adapters.computeeval import mutate, oracle
from breakwater.adapters.computeeval import problems as pr

KERNEL = textwrap.dedent("""\
    #include "k.h"
    // a comment with i < n and __syncthreads(); inside
    __global__ void __launch_bounds__(256) k(float* out, const float* in, int n) {
        int i = blockIdx.x * blockDim.x + threadIdx.x;
        __shared__ float s[256];
        const char* msg = "i < n";
        if (i < n) { s[threadIdx.x] = in[i]; }
        __syncthreads();
        double acc = 0.0;
        if (i < n) { acc += s[threadIdx.x]; atomicAdd(out, (float)acc); }
    }
    void launch(float* out, const float* in, int n) {
        k<<<(n + 255) / 256, 256>>>(out, in, n);
    }
""")


def muts(op):
    return [m for m in mutate.mutate_file("solution.cu", KERNEL, ops=(op,), cap=0)]


def test_mask_blanks_comments_and_strings_keeping_offsets():
    m = mutate.mask(KERNEL)
    assert len(m) == len(KERNEL)
    assert "a comment" not in m and '"i < n"' not in m
    assert m.count("\n") == KERNEL.count("\n")


def test_find_funcs_sees_kernel_past_launch_bounds():
    fs = mutate.find_funcs(mutate.mask(KERNEL))
    assert [(f.kind, f.name) for f in fs] == [("global", "k")]


def test_sync_remove_ignores_comment_and_hits_code():
    ms = muts("sync_remove")
    assert len(ms) == 1
    assert "__syncthreads();\n    double" not in ms[0].source
    assert "a comment with i < n and __syncthreads(); inside" in ms[0].source


def test_bound_off_by_one_only_device_conditions():
    ms = muts("bound_off_by_one")
    assert len(ms) == 2                         # two `if (i < n)` in the kernel
    assert all("i <= n" in m.source for m in ms)
    assert all('"i < n"' in m.source for m in ms)   # string literal untouched


def test_tail_and_launch_ops():
    (t,) = muts("tail_drop")
    assert "((n) / 256)" in t.source
    (g,) = muts("grid_half")
    assert "bw_half((n + 255) / 256)" in g.source and "dim3 bw_half(dim3 d)" in g.source
    (b,) = muts("block_half")
    assert "bw_half(256)>>>" in b.source


def test_atomic_plain_keeps_old_value_semantics_and_compiles_for_float():
    (a,) = muts("atomic_plain")
    assert "bw_plain_add((out), ((float)acc))" in a.source
    assert "o | x" not in a.source              # no int-only op instantiated for float


def test_smem_early_oob_double():
    (s,) = muts("smem_shrink")
    assert "s[((256) / 2)]" in s.source
    (e,) = muts("early_return")
    assert "if (threadIdx.x == blockDim.x - 1) return;" in e.source
    (o,) = muts("oob_write")
    assert "out[n] = out[(n) - 1]" in o.source
    (d,) = muts("float_for_double")
    assert "float acc = 0.0;" in d.source


def test_count_minus_one_on_launch_size_arg():
    (c,) = muts("count_minus_one")
    assert "(out, in, (n - 1))" in c.source


def test_cap_spreads_and_dedupes():
    ms = mutate.mutate_file("solution.cu", KERNEL, cap=1)
    assert len({m.sha for m in ms}) == len(ms)
    assert max(sum(1 for m in ms if m.op == op) for op in mutate.OPS) == 1


PROBLEM = {"task_id": "toy/0", "group": "cuda-kernels", "type": "cuda_cpp",
           "test_files": [{"path": "test/test_main.cu", "content": textwrap.dedent("""\
               int main() { srand(42); std::mt19937 gen(7); const int N = 1000;
                 int BLOCK_SIZE = 256; return 0; }""")}],
           "baseline_solution": {"type": "file", "files": [{"path": "solution.cu", "content": KERNEL}]}}


def test_perturbations_reseed_and_resize_one_constant():
    vs = oracle.perturbations(PROBLEM)
    kinds = [v["kind"] for v in vs]
    assert kinds.count("reseed") == 3 and kinds.count("resize") == 3
    for v in vs:
        c = v["test_files"][0]["content"]
        assert "BLOCK_SIZE = 256" in c          # launch config never perturbed
        if v["kind"] == "reseed":
            assert "srand(42)" not in c and "gen(7)" not in c and "N = 1000" in c
    assert {v["note"] for v in vs if v["kind"] == "resize"} == {"N = 1000 -> 999", "N = 1000 -> 1001",
                                                               "N = 1000 -> 2003"}


def test_size_table_variant_shrinks_every_case():
    p = {"test_files": [{"path": "t.cu", "content": "int inputSize[3] = {6, 1, 64};\n"}]}
    (v,) = oracle.perturbations(p)
    assert v["test_files"][0]["content"] == "int inputSize[3] = {5, 1, 63};\n"


def _raw(recs):
    return b"".join(len(r).to_bytes(8, "little") + r for r in recs)


def T(*arrays):
    from breakwater.adapters.computeeval.runtime import pack_d2h
    return oracle.records(zlib.compress(pack_d2h(_raw([struct.pack(f"<{len(x)}f", *x) for x in arrays]))))


def test_transcript_compare():
    a = T((1, 2, 3, 4))
    assert oracle.compare_transcripts(a, a, a)["verdict"] == "same"
    noisy = T((1, 2, 3, 4.0000005))
    assert oracle.compare_transcripts(a, noisy, T((1, 2, 3, 4.0000002)))["verdict"] == "same"
    assert oracle.compare_transcripts(a, noisy, T((1, 2, 3, 6)))["verdict"] == "differs"
    assert oracle.compare_transcripts([], [], a)["verdict"] == "inconclusive"
    assert oracle.compare_transcripts(a, a, T((1, 2, 3, 9)))["verdict"] == "differs"
    assert oracle.compare_transcripts(a, a, T((1, 2, 3, 4.000001)))["verdict"] == "precision"
    assert oracle.compare_transcripts(a, a, T((1, 2, 3, 4), (1, 2, 3, 4)))["verdict"] == "differs"


def test_large_copies_are_sampled_but_compared_exactly(monkeypatch):
    from breakwater.adapters.computeeval import runtime as rt
    monkeypatch.setattr(rt, "D2H_FULL_BYTES", 64)
    big = list(range(100))
    a, b = T(big), T(big[:-1] + [0])          # differs only in the last word
    assert a[0].stride > 1 and len(a[0]) < 400 and a[0].n == 400
    assert not a[0].same(b[0])
    assert oracle.compare_transcripts(a, a, b)["verdict"] in ("differs", "inconclusive")


def test_trial_ids_are_content_addressed():
    f = pr.solution_files(PROBLEM)
    t1 = pr.trial_id("ref", PROBLEM, f, "none", 0)
    assert t1 == pr.trial_id("ref", dict(PROBLEM), [dict(x) for x in f], "none", 0)
    assert t1 != pr.trial_id("ref", PROBLEM, f, "memcheck", 0)
    assert t1.startswith(pr.RUNTIME_TAG + "/ref/toy_0/")


def test_runnable_filter():
    assert pr.why_not_runnable({"type": "cuda_cpp", "compute_capability": "10.0"})
    assert pr.why_not_runnable({"type": "cuda_cpp", "requires_datacenter_gpu": True})
    assert pr.why_not_runnable({"type": "cuda_python"})
    assert pr.why_not_runnable({"type": "cuda_cpp", "compute_capability": "8.9"}) is None


def test_runtime_maps_grader_output(tmp_path, monkeypatch):
    monkeypatch.setenv("BW_ARTIFACTS", f"file://{tmp_path}/art")
    import importlib
    from breakwater.core import config, storage
    importlib.reload(config)
    monkeypatch.setattr(storage, "CFG", config.Config(), raising=False)
    from breakwater.adapters.computeeval import runtime as rt
    stub = tmp_path / "stub.py"
    stub.write_text(textwrap.dedent("""\
        import json, sys
        inp = json.load(open(sys.argv[1]))
        ok = "GOOD" in inp["solution_files"][0]["content"]
        json.dump({"passed": ok, "skipped": False, "phase": "passed" if ok else "test",
                   "build_output": "", "test_output": "x" * 5000, "sanitizer": None,
                   "commands": [], "env": {}, "wall_s": 0.1}, open(sys.argv[2], "w"))
    """))
    monkeypatch.setattr(rt, "GRADER_PY", sys.executable)
    monkeypatch.setattr(rt, "GRADE_SCRIPT", stub)
    digest = storage.put_blob(json.dumps({**PROBLEM, "timeout_seconds": 5}).encode())
    task = pr.task_blob(PROBLEM, digest)
    for content, outcome in (("GOOD", "pass"), ("BAD", "fail")):
        trial = {"trial_id": "t/" + content, "experiment_id": "e", "task_id": "ce_toy_0",
                 "spec": {"solution_files": [{"path": "solution.cu", "content": content}]}}
        res = rt.ComputeEvalRuntime().run_trial(trial, task)
        assert res["outcome"] == outcome
        assert len(res["detail"]["test_tail"]) == 3000
        assert len(res["artifacts"]) == 2


@pytest.mark.skipif(not pr.DEFAULT_PROBLEMS.exists(), reason="pinned dataset not downloaded")
def test_pinned_dataset_and_survey_counts():
    ps = pr.load_problems()
    assert len(ps) == 591
    run = [p for p in ps if pr.why_not_runnable(p) is None]
    assert len(run) == 508


def test_public_copies_drop_dataset_text(tmp_path):
    import gzip
    from breakwater.adapters.computeeval import redact
    row = {"trial_id": "t", "outcome": "fail", "artifacts": ["s3://x"],
           "last_error": "execution error: grader exit=1: b'Traceback ... test_main.cu'",
           "detail": {"phase": "test", "passed": False, "wall_s": 1.0, "label": "orig", "env": {},
                      "d2h": None, "test_tail": "expected 42 got 41", "build_tail": "warning: int x = y[i];",
                      "cases": [{"case": 0, "ok": False, "detail": "assert(a == b) failed"}],
                      "commands": [{"tag": "build", "exit": 0, "command": "nvcc ...", "seconds": 1.0,
                                    "timed_out": False, "timeout_s": 60.0}],
                      "sanitizer": {"status": "failed", "reason": "memcheck: sanitizer reported 3 error(s) or warning(s)",
                                    "tools": [{"tool": "memcheck", "status": "failed", "reason": "r",
                                               "log_tail": "at kernel in solution.cu:12", "return_code": 1,
                                               "timed_out": False, "wall_seconds": 2.0}]}}}
    with gzip.open(tmp_path / "results.jsonl.gz", "wt") as f:
        f.write(json.dumps(row) + "\n")
    (tmp_path / "survivors.json").write_text(json.dumps([{
        "task": "CUDA/1", "op": "bound_off_by_one", "line": 3, "class": "confirmed_wrong",
        "note": "`<` -> `<=` in `i < n`",
        "evidence": [{"tier": "variant", "note": "n = 2 -> 1", "test_tail": "x 5.00", "phase": "test"},
                     {"tier": "sanitizer", "reason": "memcheck: sanitizer reported 3 error(s) or warning(s)"}]}]))
    written = {p.name for p in redact.write(tmp_path)}
    assert written == {"results.public.jsonl.gz", "survivors.public.json"}
    text = gzip.open(tmp_path / "results.public.jsonl.gz", "rt").read() + (tmp_path / "survivors.public.json").read_text()
    for leaked in ("expected 42", "int x", "assert(a", "solution.cu:12", "test_main", "i < n", "n = 2", "x 5.00", "s3://"):
        assert leaked not in text, leaked
    pub = json.loads(gzip.open(tmp_path / "results.public.jsonl.gz", "rt").readline())
    assert pub["outcome"] == "fail" and pub["detail"]["commands"][0]["exit"] == 0
    assert pub["detail"]["sanitizer"]["tools"][0]["status"] == "failed"
    surv = json.loads((tmp_path / "survivors.public.json").read_text())[0]
    assert surv["class"] == "confirmed_wrong" and surv["evidence"][1]["reason"].startswith("memcheck")


def test_problem_scope_belongs_to_one_invocation(tmp_path):
    from breakwater.adapters import computeeval as ce
    from breakwater.audit import runs
    run = runs.Run.create("computeeval", "r", tmp_path / "r",
                          args={"limit": 2, "tasks": "CUDA/1", "reps": 3})
    opts = ce.options(runs.Run.load(run.dir))    # a later report: everything in the ledger
    assert (opts.limit, opts.tasks, opts.reps) == (None, None, 3)
    ce.scope(run, run.args)                      # the audit that was narrowed
    opts = ce.options(run)
    assert (opts.limit, opts.tasks) == (2, ["CUDA/1"])


def test_commands_find_a_published_run_and_do_not_invent_one(tmp_path, monkeypatch):
    import argparse
    from breakwater.adapters.computeeval import commands
    monkeypatch.setenv("BW_RUNS", str(tmp_path / "runs"))
    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(run_id="ce-x", out=None)
    with pytest.raises(SystemExit):
        commands._run(args)
    (tmp_path / "studies" / "computeeval" / "ce-x").mkdir(parents=True)
    run = commands._run(args)
    assert run.dir.name == "ce-x" and not (run.dir / "run.json").exists()
