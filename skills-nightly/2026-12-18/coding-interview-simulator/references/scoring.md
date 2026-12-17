# How the score is computed

## Correctness: 60 points

`60 x passed / total`. The tests are:

- the examples shown to the candidate,
- the hidden tests from the bank, each named after the case it probes (empty, duplicates, touching, greedy fails,
  deep recursion...),
- one "generated inputs" test: the first answer at every timed size is compared with the reference solution.

Each test runs in a separate Python process (`python -I`). All tests share an 8-second limit; if that runs out,
the test that was running is marked `timeout` and the others run one at a time with 3 seconds each. Anything the
solution prints is captured and ignored. A file that does not import, or has no function with the expected name,
scores 0.

## Efficiency: 25 points

The solution runs on generated inputs of growing size (usually 1,000 to 128,000 elements; 4,096 to 1,048,576 for
the binary search problem). For each size the fastest of several calls counts, with the garbage collector off. A
least-squares line through log(time) against log(size), using calls of 50 µs or more, gives the exponent:

| Exponent | Class |
|---|---|
| under 0.45 | O(1) or O(log n) |
| 0.45 to 1.75 | O(n) or O(n log n) |
| 1.75 to 2.5 | O(n^2) |
| 2.5 and above | O(n^3) or worse |

| Status | Points | Meaning |
|---|---|---|
| ok | 25 | finished every size; class at or below the target |
| slower than expected | 10 | finished every size but grows faster than the target |
| too slow | 0 | one call took over a second (or 40 s in all) before the largest size |
| crashes at scale | 0 | an exception at a generated size, most often `RecursionError` |

When every call at the largest size takes under 0.1 ms, growth is too small to measure and the status is ok.

## Process: 15 points (only with a transcript)

| Signal | Points | How it is detected |
|---|---|---|
| Clarifying questions | 3 | a candidate sentence ending in `?` before the code starts |
| Approach before code | 3 | approach words (hash map, sort, two pointers, BFS, brute force...) before the first code line |
| Complexity stated | 3, or 1 if it does not match the measurement | `O(...)` or "linear time", "quadratic" |
| Edge cases named | 3 | empty, duplicates, zero, negative, single, overflow, cycle... |
| Tested or traced | 3 | trace, walk through, dry run, test with... after the code starts |

The code is taken to start at the first candidate line with a code fence, `def name(`, or phrases such as
"let me code". Hints are lines from the interviewer containing the word "hint"; they are counted, not subtracted.

Without a transcript, the score is (correctness + efficiency) / 85 x 100.

## Bands

- **Strong**: score 85 or more, every test passes and efficiency is ok.
- **Mixed**: score 60 or more.
- **Needs work**: below 60.

Bands describe this practice session only.
