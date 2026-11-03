"""Failure-testing and performance-benchmark harness for Breakwater.

Entry point: ``python -m breakwater.k8sbench {campaign,scale,analyze,inject,env}``.

Layout:
  workload   deterministic trial specs (CPU-bound hash chains, built-in suite mix)
  faults     fault injectors behind one interface (pod kill, stall, node loss,
             spot interruption, database restart, network partition)
  backends   where faults land: local worker processes, kind, AWS/EKS
  events     fault provenance in Postgres (`fault_injected` + snapshot of the
             trials running on the affected workers, on the database clock)
  analysis   every number in a report, computed from Postgres rows
  campaign   submit N trials, inject a fault schedule, drain, analyze
  scaling    pinned worker counts, steady-state throughput, scaling efficiency
  reporting  environment metadata + reports/k8s/<run-id>/{report.json,report.md}

See docs/failure-testing.md.
"""
