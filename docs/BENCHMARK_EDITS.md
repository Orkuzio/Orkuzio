# Code editing benchmark — local models

Run on 2026-12-02 with `backend/scripts/bench_edits.py` on `examples/edit-bench`: 8 fixing tasks, up to 12 steps with the real tools and the work table's instructions; one repetition (results vary a little from run to run). A task succeeds if the proposals, once applied, pass the check (and `php -l` for PHP files).

| Model | Passed | Edits succeeded/tried | Only described | php -l failed | Average time | Average output tokens |
|---|---|---|---|---|---|---|
| `qwen3:8b+think` | **7/8** | 10/12 | 0 | 0 | 26 s | 1854 |
| `qwen3:8b` | **6/8** | 6/10 | 2 | 0 | 5 s | 305 |
| `mistral-small:24b` | **5/8** | 6/6 | 1 | 0 | 14 s | 203 |
| `llama3.1:8b` | **1/8** | 1/1 | 2 | 0 | 3 s | 207 |
| `qwen2.5-coder:7b` | **1/8** | 1/2 | 3 | 0 | 4 s | 197 |
| `qwen2.5-coder:14b` | **0/8** | 0/0 | 0 | 0 | 6 s | 195 |

## By task

| Task | `qwen3:8b+think` | `qwen3:8b` | `mistral-small:24b` | `llama3.1:8b` | `qwen2.5-coder:7b` | `qwen2.5-coder:14b` |
|---|---|---|---|---|---|---|
| `somma` (sum) | ✅ | ✅ | ✅ | ❌ | ✅ | ❌ |
| escape | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ |
| log | ✅ | ❌ descr. | ✅ | ❌ | ❌ | ❌ |
| nonce | ✅ | ✅ | ❌ | ❌ descr. | ❌ descr. | ❌ |
| `ciclo` (loop) | ❌ | ❌ descr. | ❌ descr. | ❌ descr. | ❌ descr. | ❌ |
| `media` (average) | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `rinomina` (rename) | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ |
| `nuovo file` (new file) | ✅ | ✅ | ✅ | ✅ | ❌ descr. | ❌ |

## Suggested order for the Auto ladder (agents that edit)

From the lightest that succeeds to the most capable: models that almost never propose correct changes are no use as rungs for agents that edit.

1. `llama3.1:8b`
2. `qwen2.5-coder:7b`
3. `qwen3:8b`
4. `mistral-small:24b`
5. `qwen3:8b+think`

## Reading the results

- **`qwen3:8b` is the right starting point:** 6/8 in 5 seconds per task. Reasoning (`+think`) adds one task (7/8) but
  takes 5 times as long, and once it got lost in its reasoning (12,288 repeated tokens, before the loop check applied
  there too).
- **`mistral-small:24b`** gets 5/8 with no editing errors, but it is slow (it does not fit entirely in a 16 GB GPU) and
  sometimes does not start: useful as a rung, not as a start.
- **`qwen2.5-coder` and `llama3.1:8b` are no use to agents that edit:** they write the call as text (often followed by the
  handoff) or stop without proposing. With the recovery of calls inside the text, added after this run,
  `qwen2.5-coder:14b` goes from 0/8 to 2/8 and is still the worst.
- **`ciclo`** almost never succeeds at the first try: many models say the loop is already right (*descr.*: the change was
  only described). Run again on its own, `qwen3:8b+think` fixes it (`i <= a`): it is the task most sensitive to variability.

Recommended ladder for agents that edit: `qwen3:8b` → `qwen3:8b+think` → `mistral-small:24b` → cloud (Claude). Leave out
`qwen2.5-coder:14b`, and `gemma3:12b`, which does not use tools.
