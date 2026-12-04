"""The built-in suite as a benchmark.

Small Python tasks, several with a planted verifier flaw. The queue's own
tests and the chaos demo use them as a workload, and `breakwater audit` with no
--benchmark audits them, which is the quickest check that an install works:
every planted flaw should be reported and no unplanted task should be.
"""
from ..core.suite import TASKS
from .base import Benchmark


class Builtin(Benchmark):
    name = "builtin"
    title = "built-in validation suite (Python tasks, some with planted verifier flaws)"
    source_help = "unused: the tasks ship with Breakwater"

    def load(self, source=None, ids=None):
        return {k: v for k, v in TASKS.items() if not ids or k in ids}


BENCHMARK = Builtin()
