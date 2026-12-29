# Chaos eval results (simulated)

48 runs · 2 questions × 12 scenarios × 2 mode(s). `answered` = success or degraded (an honest partial answer).

| mode | answered | met expected outcome | mean judge score | mean latency | mean tokens | total est. cost |
|---|---|---|---|---|---|---|
| **resilient** | 24/24 | 24/24 | 7.7 | 2.5s | 3,636 | $0.0184 |
| **naive** | 16/24 | 8/24 | 7.2 | 1.5s | 2,105 | $0.0109 |

## Per scenario

| scenario | expected | resilient outcome | naive outcome | faults (recovered) | retries | fallbacks | replans |
|---|---|---|---|---|---|---|---|
| happy_path | success | success, success | success, success | 0 (0) | 0 | 0 | 0 |
| flaky_worker | success | success, success | degraded, degraded | 4 (4) | 0 | 2 | 0 |
| rate_limit_storm | success | success, success | failed, failed | 6 (6) | 0 | 0 | 0 |
| provider_outage | success | success, success | failed, failed | 12 (12) | 0 | 6 | 0 |
| malformed_output | success | success, success | degraded, degraded | 2 (2) | 0 | 0 | 0 |
| hallucinating_worker | success | success, success | degraded, degraded | 2 (2) | 2 | 0 | 0 |
| dead_worker | success | success, success | degraded, degraded | 4 (4) | 2 | 0 | 2 |
| persistent_hallucination | degraded | degraded, degraded | degraded, degraded | 4 (0) | 2 | 0 | 0 |
| search_outage | degraded | degraded, degraded | degraded, degraded | 6 (6) | 0 | 0 | 0 |
| judge_down | success | success, success | success, success | 14 (14) | 0 | 0 | 0 |
| crash_and_resume | success | success ⟲, success ⟲ | crashed, crashed | 2 (2) | 0 | 0 | 0 |
| cascading_failure | success | success, success | failed, failed | 20 (20) | 4 | 6 | 2 |

⟲ = crashed, then resumed from the SQLite checkpoint. Fault/retry columns are for the first mode listed.
