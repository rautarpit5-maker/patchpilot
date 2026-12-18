# PatchPilot Evaluation Report (`eval-c82bacad`)

- **Provider / Model:** `mock` / `patchpilot-mock-v1`
- **Sandbox Backend:** `local`
- **Pass Rate (Hidden Tests):** **5/5 (100.0%)**
- **Avg Steps:** 7.40 | **Avg Latency:** 1042 ms | **Avg Tool Error Rate:** 15.9%
- **Total Tokens:** 51945

## Per-Task Results

| Task | Category | Passed | Hidden Tests | Failure Mode | Steps | Diff Lines | Tool Err % | Latency (ms) |
|---|---|---:|---:|---|---:|---:|---:|---:|
| `config_merge_deep` | self-repair | PASS | PASS | `passed` | 9 | 9 | 22.2% | 1369 |
| `csv_parser_quotes` | parsing | PASS | PASS | `passed` | 7 | 19 | 14.3% | 950 |
| `discount_bug` | logic-boundary | PASS | PASS | `passed` | 7 | 10 | 14.3% | 947 |
| `lru_cache_eviction` | data-structures | PASS | PASS | `passed` | 7 | 6 | 14.3% | 978 |
| `rate_limiter_window` | concurrency-state | PASS | PASS | `passed` | 7 | 6 | 14.3% | 968 |

## Failure Breakdown

- `passed`: 5
