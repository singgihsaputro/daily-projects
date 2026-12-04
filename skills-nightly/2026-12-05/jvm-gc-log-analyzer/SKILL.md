---
name: jvm-gc-log-analyzer
description: Finds why a Java, Kotlin or Scala service has long garbage collection pauses, high GC overhead or a growing heap, from its GC log, offline. Reads JDK 9+ unified logs (-Xlog:gc*) for G1, Parallel, Serial, ZGC and Shenandoah, and JDK 8 logs (-XX:+PrintGCDetails, -verbose:gc) for Parallel, CMS and G1. Reports pause percentiles per pause type, throughput, and the lowest heap after GC over time, and names the causes - memory leak or heap too small, Full GCs, evacuation failures (to-space exhausted), humongous allocations, metaspace, System.gc() calls, ZGC allocation stalls, Shenandoah degenerated GCs, CMS concurrent mode failures, and GC threads starved of CPU by container limits - each with the JVM flag or code change that fixes it. Use when the user shares a GC log or asks about GC pauses, latency spikes from GC, or a JVM running out of memory.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# JVM GC Log Analyzer

A GC log answers "is the JVM spending its time collecting, and why", but a day of
logging is tens of thousands of lines in one of a dozen formats. This skill parses
it, computes the numbers that matter (pause percentiles, throughput, the heap that
stays live after each GC), and maps what it sees to the cause and the fix.

## What you need

The GC log from the period with the problem, ideally a few hours.

- JDK 9+: `-Xlog:gc*,gc+heap=debug:file=/var/log/app/gc.log:time,uptime,level,tags:filecount=5,filesize=20m`
  (plain `-Xlog:gc` works too, with less detail).
- JDK 8: `-XX:+PrintGCDetails -XX:+PrintGCDateStamps -Xloggc:/var/log/app/gc.log`.
- Kubernetes: write it to a mounted volume, or `kubectl cp` it out of the pod; with
  `-Xlog:gc:stdout` it is in the pod log mixed with the application's lines, which
  works if the GC lines are kept intact.
- Rotated files: pass them oldest first.

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it only reads the files):

   ```bash
   python3 scripts/gc_log.py gc.log.0 gc.log.1 gc.log
   ```

   `--pause-goal 100` checks young pauses against your goal (default 200 ms for G1,
   its MaxGCPauseMillis default); `--json` for machine-readable output. Exit code 1
   means it found problems, 2 means the input isn't a GC log.

2. Read the **Verdict**, the pause table and the findings:

   | Finding | What it means |
   |---|---|
   | Live data keeps growing | The heap left after GC rises across the log: a leak, or a heap too small for the live set |
   | Full GC | Stop-the-world collection of the whole heap; in G1/ZGC a sign the concurrent collector fell behind |
   | Evacuation failure | G1 ran out of free regions during a young GC |
   | Humongous allocations | Objects of half a region or more (big arrays, buffers) |
   | Metaspace / System.gc() | GCs triggered by class loading or explicit calls, not by the heap |
   | Allocation stall | ZGC/Shenandoah made application threads wait for memory |
   | GC threads waited for CPU | Wall time far above CPU time: container CPU throttling, swapping |

   `references/fixes.md` has the flags and code changes for each, and what to look
   for in a heap dump.

3. Connect it to the application: a leak points to a heap dump (`jcmd <pid>
   GC.heap_dump`) and the code that fills the biggest collection; humongous
   allocations point to code that buffers whole files or responses; System.gc()
   points to a library or monitoring agent.

4. Say how to confirm: after the change, the same report should show the lowest
   heap after GC flat, no Full GCs, and p99 pauses under the goal.

## Output

The verdict in one sentence, the pause numbers that support it, each finding with
its evidence, and the flag or code change to try first.

## Limits

- Only stop-the-world pauses are counted in throughput; ZGC and Shenandoah's
  concurrent work also costs CPU that this doesn't show.
- OpenJ9 (IBM) verbose GC XML is not parsed.
- One log is one JVM: compare instances separately.
- A growing live set over a short log can be a warm-up (caches filling); look at
  several hours before calling it a leak.
