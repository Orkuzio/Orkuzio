# Code editing benchmark — local models

Run on 2026-12-29 with `backend/scripts/bench_edits.py` on `examples/edit-bench`: 8 fixing tasks, up to 12 steps with the real tools and the work table's instructions; one repetition (results vary a little from run to run). A task succeeds if the proposals, once applied, pass the check (and `php -l` for PHP files).

| Model | Passed | Edits succeeded/tried | Only described | php -l failed | Average time | Average output tokens |
|---|---|---|---|---|---|---|
| `qwen3:8b` | **6/8** | 9/10 | 1 | 0 | 5 s | 230 |
| `qwen3:8b+think` | **5/8** | 9/11 | 1 | 0 | 33 s | 1888 | (errors: 1)
| `qwen2.5-coder:14b` | **4/8** | 5/6 | 0 | 0 | 8 s | 263 |
| `mistral-small:24b` | **4/8** | 6/10 | 0 | 0 | 23 s | 299 |
| `llama3.1:8b` | **1/8** | 2/5 | 1 | 0 | 4 s | 198 |
| `qwen2.5-coder:7b` | **1/8** | 1/1 | 1 | 0 | 4 s | 183 |

## By task

| Task | `qwen3:8b` | `qwen3:8b+think` | `qwen2.5-coder:14b` | `mistral-small:24b` | `llama3.1:8b` | `qwen2.5-coder:7b` |
|---|---|---|---|---|---|---|
| somma | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ |
| escape | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ |
| log | ❌ | ✅ | ❌ | ✅ | ❌ | ❌ |
| nonce | ✅ | ❌ | ✅ | ❌ | ❌ | ❌ |
| ciclo | ❌ descr. | ❌ descr. | ❌ | ❌ | ❌ descr. | ❌ descr. |
| media | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| rinomina | ✅ | ✅ | ❌ | ✅ | ❌ | ❌ |
| nuovo file | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

## Three runs

The tables above are the last of three runs made on the same day, after the changes to `propose_edit` described in
[the real project benchmark](BENCHMARK_REAL.md). The last column is the total of the three runs made before them.

| Model | Run 1 | Run 2 | Run 3 | Total | Average time | Before |
|---|---|---|---|---|---|---|
| `qwen3:8b` | 6 | 6 | 6 | **18/24** | 5 s | 18/24 |
| `qwen3:8b+think` | 6 | 6 | 5 | **17/24** | 29 s | 19/24 |
| `qwen2.5-coder:14b` | 5 | 7 | 4 | **16/24** | 8 s | 9/24 |
| `mistral-small:24b` | 4 | 5 | 4 | **13/24** | 20 s | 13/24 |
| `llama3.1:8b` | 1 | 0 | 1 | **2/24** | 3 s | 3/24 |
| `qwen2.5-coder:7b` | 0 | 0 | 1 | **1/24** | 4 s | 1/24 |

## Reading the results

- **`qwen3:8b` is the right starting point:** 6 out of 8 in all six runs, in 5 seconds per task.
- **Reasoning (`+think`) does not help here:** about the same result, and it takes about 6 times as long.
- **`qwen2.5-coder:14b` is the one that improved,** from 9 to 16 out of 24, but it varies a lot (4 to 7 out of 8).
- **`mistral-small:24b`** is slower and gets fewer tasks right: useful as a rung, not as a start.
- **`llama3.1:8b` and `qwen2.5-coder:7b` are no use to agents that edit.**
- Differences of one or two tasks out of 24 are not significant.
- **These are small files, and the request names the file.** On a real project see [the real project benchmark](BENCHMARK_REAL.md).

Recommended ladder for agents that edit: `qwen3:8b` → `qwen3:8b+think` → `mistral-small:24b` → cloud (Claude).
