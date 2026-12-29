# Chaos eval results (groq), run 1: before the quota/truncation fixes

24 runs · 2 questions × 12 scenarios × 1 mode(s). `answered` = success or degraded (an honest partial answer).

| mode | answered | met expected outcome | mean judge score | mean latency | mean tokens | total est. cost |
|---|---|---|---|---|---|---|
| **resilient** | 22/24 | 15/24 | 6.2 | 57.9s | 9,620 | $0.0525 |

## Per scenario

| scenario | expected | resilient outcome | faults (recovered) | retries | fallbacks | replans |
|---|---|---|---|---|---|---|
| happy_path | success | success, success | 0 (0) | 0 | 0 | 0 |
| flaky_worker | success | success, success | 6 (6) | 1 | 2 | 0 |
| rate_limit_storm | success | degraded, degraded | 12 (8) | 3 | 1 | 0 |
| provider_outage | success | success, success | 18 (18) | 1 | 7 | 0 |
| malformed_output | success | success, success | 4 (4) | 1 | 0 | 0 |
| hallucinating_worker | success | degraded, success | 3 (1) | 2 | 0 | 0 |
| dead_worker | success | degraded, degraded | 10 (0) | 5 | 0 | 2 |
| persistent_hallucination | degraded | degraded, degraded | 6 (2) | 4 | 0 | 0 |
| search_outage | degraded | failed, failed | 25 (13) | 6 | 0 | 0 |
| judge_down | success | success, success | 16 (16) | 0 | 1 | 0 |
| crash_and_resume | success | success ⟲, success ⟲ | 35 (35) | 0 | 6 | 0 |
| cascading_failure | success | degraded, degraded | 67 (46) | 5 | 6 | 2 |

⟲ = crashed, then resumed from the SQLite checkpoint. Fault/retry columns are for the first mode listed.
