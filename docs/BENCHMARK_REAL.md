# Real project benchmark — local models

Run on 2026-12-29 with `backend/scripts/bench_real.py` on a copy of ORKUZIO's own backend (267 Python files). Each of the 8 tasks puts one small fault back into the code. The request, in Italian, describes the symptom; the second table also names the file. A task succeeds if the module's real tests pass with the proposed changes; changes to the tests do not count. One agent, one repetition.

## Symptom only: the model has to find the place

| Model | Fixed | No change proposed | Average steps | Average time |
|---|---|---|---|---|
| `gpt-oss:20b` | **2/8** | 4 | 20 | 69 s |
| `mistral-small:24b` | **0/8** | 8 | 10 | 31 s |
| `qwen3:8b` | **0/8** | 8 | 13 | 41 s |
| `qwen3:8b+think` | **0/8** | 8 | 6 | 58 s |

| Task | `gpt-oss:20b` | `mistral-small:24b` | `qwen3:8b` | `qwen3:8b+think` |
|---|---|---|---|---|
| due today | ✅ | ❌ no change | ❌ no change | ❌ error |
| GPU context | ✅ | ❌ no change | ❌ no change | ❌ no change |
| error backoff | ❌ wrong fix | ❌ no change | ❌ no change | ❌ no change |
| ambiguous edit | ❌ no change | ❌ no change | ❌ no change | ❌ no change |
| attempt limit | ❌ no change | ❌ no change | ❌ no change | ❌ no change |
| expected failures | ❌ no change | ❌ no change | ❌ no change | ❌ no change |
| name in command | ❌ error | ❌ no change | ❌ no change | ❌ no change |
| empty ladder | ❌ error | ❌ no change | ❌ no change | ❌ no change |

## Symptom and file

| Model | Fixed | No change proposed | Average steps | Average time |
|---|---|---|---|---|
| `gpt-oss:20b` | **6/8** | 0 | 10 | 39 s |
| `qwen3:8b+think` | **1/8** | 4 | 8 | 118 s |
| `qwen3:8b` | **0/8** | 7 | 3 | 5 s |
| `mistral-small:24b` | **0/8** | 6 | 3 | 40 s |

| Task | `gpt-oss:20b` | `qwen3:8b+think` | `qwen3:8b` | `mistral-small:24b` |
|---|---|---|---|---|
| due today | ✅ | ❌ error | ❌ no change | ❌ error |
| GPU context | ✅ | ❌ wrong fix | ❌ no change | ❌ no change |
| error backoff | ❌ wrong fix | ✅ | ❌ wrong fix | ❌ wrong fix |
| ambiguous edit | ✅ | ❌ no change | ❌ no change | ❌ wrong fix |
| attempt limit | ✅ | ❌ no change | ❌ no change | ❌ no change |
| expected failures | ❌ wrong fix | ❌ wrong fix | ❌ no change | ❌ no change |
| name in command | ✅ | ❌ error | ❌ no change | ❌ no change |
| empty ladder | ✅ | ❌ wrong fix | ❌ no change | ❌ no change |

## Before and after the changes to `propose_edit`

The first run of the day showed that the app itself spoiled some correct fixes. `propose_edit` now removes the `+` signs copied from
a diff, restores the indentation the model lost, and corrects or refuses line ranges that would leave a duplicated line.

`gpt-oss:20b`, symptom and file, three runs of 8 tasks each:

| | Runs | Total |
|---|---|---|
| Without the changes | 1, 2, 2 | **5/24** |
| With the changes | 6, 5, 3 | **14/24** |

Two runs on each side were alternated on the same code, turning only these changes off and on.

## Reading the results

- **`gpt-oss:20b` is the only one of these models worth trying on a real project,** and only when the request names the file: about
  6 fixes out of 10. It varies a lot from run to run (3 to 6 out of 8).
- **From the symptom alone, local models are not enough:** 2 fixes out of 32 (1 and 0 out of 32 in the two runs before the changes).
- **The other three did not improve:** with the file named, 1 fix out of 24 (2 out of 24 before). They often read the file and
  propose nothing.
- **What the changes fixed most is indentation.** Without them `gpt-oss:20b` often wrote the right line without its indentation, and
  the file no longer ran.
- **Fixed after these tables:** sometimes `qwen3:8b+think` writes line breaks as the two characters `\n`, and the app refused the edit.
  In one check it refused the right fix 16 times in a row; sent again to the corrected app, all 16 calls are accepted and pass the
  tests. Two more runs of `qwen3:8b+think` with the file named gave 2 and 2 out of 8 (1 out of 8 before): too close to call it
  an improvement. In about half of the tasks it still proposes nothing.
- **What this does not measure:** cloud models, the work table (review, tests, replanning) and new features. The faults are invented and
  only one line long. The two tables at the top are a single run: a difference of one or two is not significant.

In practice: for a project of this size use a cloud model, or `gpt-oss:20b` with small requests that name the file, and read every change.
