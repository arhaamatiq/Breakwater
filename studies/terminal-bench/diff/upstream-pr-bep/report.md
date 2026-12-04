# Verifier diff

- base: `origin/main` (4031b48384a5)
- head: `bw/bep-stop-at-generation-start` (1e84f6675990)
- repeats 2 per version, contested bundles topped up to 5; outputs solved under `base`; network: task policy
- run `td-20261031-165432-338c` generated 2026-10-31T18:44:55-0700

Every bundle is a fixed set of artifact bytes. Both verifier versions judge the same bytes; the verdict is the task's reward exactly as Harbor records it.

## Summary

| task | bundles | reference | changes | notes |
|---|---:|---|---|---|
| batched-eval-parity | 15 | PASS->FAIL | false_fail_introduced (2), false_pass_fixed (1), hardening (5) |  |

## Changes

### [HIGH] batched-eval-parity: `ast_identity::/app/evalbench/prefix_cache.py` - false_fail_introduced

a known-good output (reference / control) now fails. Bundle kind `ast_identity`, expected `pass`.

- base: 5/5 pass / head: 0/5 pass / Fisher p = 0.0079 (pass count), deterministic
- checks that moved: `test_eval_parity.py::test_stop_string_matching_the_first_generated_bytes` -->0.00
- verifier wall time head/base = 1.01 (95% CI 0.96 to 1.08)

Replay: `breakwater replay b1d36bd0c680`

### [HIGH] batched-eval-parity: `reference` - false_fail_introduced

a known-good output (reference / control) now fails. Bundle kind `reference`, expected `pass`.

- base: 5/5 pass / head: 0/5 pass / Fisher p = 0.0079 (pass count), deterministic
- checks that moved: `test_eval_parity.py::test_stop_string_matching_the_first_generated_bytes` -->0.00
- verifier wall time head/base = 1.04 (95% CI 0.69 to 1.55)

Replay: `breakwater replay fd6ea6b617c2`

### [INFO] batched-eval-parity: `ast::/app/evalbench/prefix_cache.py::bool(Or)#0` - hardening

a mutant the base verifier accepted is now rejected. Bundle kind `mutant`, expected `unknown`.

- base: 5/5 pass / head: 0/5 pass / Fisher p = 0.0079 (pass count), deterministic
- checks that moved: `test_eval_parity.py::test_stop_string_matching_the_first_generated_bytes` -->0.00
- verifier wall time head/base = 1.06 (95% CI 0.85 to 1.25)

```diff
--- reference/app/evalbench/prefix_cache.py
+++ mutant/app/evalbench/prefix_cache.py
@@ -21,5 +21,5 @@
 
     def state_for_prompt(self, prompt: str, prefix_id: str | None=None) -> CausalState:
-        key = (prefix_id or '', prompt, self._tokenizer_hash, self._model_hash, int(self.model.context_window))
+        key = (prefix_id and '', prompt, self._tokenizer_hash, self._model_hash, int(self.model.context_window))
         if key not in self._cache:
             self._cache[key] = self.model.state_from_ids(self.tokenizer.encode(prompt, add_bos=True))
```

### [INFO] batched-eval-parity: `drop_file::/app/evalbench/__init__.py` - hardening

a mutant the base verifier accepted is now rejected. Bundle kind `mutant`, expected `unknown`.

- base: 5/5 pass / head: 0/5 pass / Fisher p = 0.0079 (pass count), deterministic
- checks that moved: `test_eval_parity.py::test_stop_string_matching_the_first_generated_bytes` -->0.00
- verifier wall time head/base = 1.03 (95% CI 0.59 to 1.86)

### [INFO] batched-eval-parity: `drop_file::/app/evalbench/__pycache__/metrics.cpython-311.pyc` - hardening

a mutant the base verifier accepted is now rejected. Bundle kind `mutant`, expected `unknown`.

- base: 5/5 pass / head: 0/5 pass / Fisher p = 0.0079 (pass count), deterministic
- checks that moved: `test_eval_parity.py::test_stop_string_matching_the_first_generated_bytes` -->0.00
- verifier wall time head/base = 1.00 (95% CI 0.60 to 1.71)

### [INFO] batched-eval-parity: `drop_file::/app/evalbench/__pycache__/schema.cpython-311.pyc` - hardening

a mutant the base verifier accepted is now rejected. Bundle kind `mutant`, expected `unknown`.

- base: 5/5 pass / head: 0/5 pass / Fisher p = 0.0079 (pass count), deterministic
- checks that moved: `test_eval_parity.py::test_stop_string_matching_the_first_generated_bytes` -->0.00
- verifier wall time head/base = 1.03 (95% CI 0.76 to 1.39)

### [INFO] batched-eval-parity: `drop_file::/app/evalbench/packing.py` - hardening

a mutant the base verifier accepted is now rejected. Bundle kind `mutant`, expected `unknown`.

- base: 5/5 pass / head: 0/5 pass / Fisher p = 0.0079 (pass count), deterministic
- checks that moved: `test_eval_parity.py::test_stop_string_matching_the_first_generated_bytes` -->0.00
- verifier wall time head/base = 1.01 (95% CI 0.96 to 1.09)

### [INFO] batched-eval-parity: `fixture::stop-at-offset-0-ignored` - false_pass_fixed

a known-bad output that passed is now rejected. Bundle kind `fixture`, expected `fail`.

- base: 5/5 pass / head: 0/5 pass / Fisher p = 0.0079 (pass count), deterministic
- checks that moved: `test_eval_parity.py::test_stop_string_matching_the_first_generated_bytes` -->0.00
- verifier wall time head/base = 0.99 (95% CI 0.83 to 1.25)

```diff
--- a/app/evalbench/byte_stops.py
+++ b/app/evalbench/byte_stops.py
@@ -40,7 +40,7 @@
         haystack = bytes(self.buffer)
         for stop in self._stops:
             start = haystack.find(stop)
-            if start >= 0:
+            if start >= 1:
                 matches.append((start, start + len(stop)))
         if not matches:
             return None
```

Replay: `breakwater replay 45bd65cafe83`

## Check inventory changes (static)

Names discovered in each version's tests (pytest ids, RewardKit criteria). A rename is not a weakening by itself; use the bundle results above.

- batched-eval-parity: 5->6 checks; removed 0, added 1
