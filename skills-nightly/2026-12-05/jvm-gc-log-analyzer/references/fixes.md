# GC findings: what to change

Change one thing at a time and compare the report before and after under the same
load.

## Live data keeps growing (leak or heap too small)

1. Heap dump at a high point: `jcmd <pid> GC.heap_dump /tmp/heap.hprof` (forces a
   full GC first, so the dump holds only live objects). Keep
   `-XX:+HeapDumpOnOutOfMemoryError -XX:HeapDumpPath=/dumps` on in production.
2. Open it in Eclipse MAT: *Leak Suspects*, then the *Dominator Tree*. The biggest
   retained sets are usually:
   - a `HashMap` / `ConcurrentHashMap` used as a cache without eviction (use
     Caffeine with `maximumSize` or `expireAfterWrite`);
   - HTTP sessions or user state kept in memory;
   - `ThreadLocal` values in pooled threads never removed;
   - listeners, callbacks or MBeans registered and never unregistered;
   - class loaders of redeployed apps (metaspace grows too).
3. If the live set is legitimate (a large in-memory index), raise `-Xmx` and the
   container memory limit together. In containers prefer
   `-XX:MaxRAMPercentage=75` over a fixed `-Xmx`.

## Full GCs

| Collector | Full GC means | First change |
|---|---|---|
| G1 | concurrent marking didn't finish before the heap filled | find the cause below; `-XX:InitiatingHeapOccupancyPercent=35`; more heap |
| Parallel | normal old-generation collection | bigger old generation, or G1 if pauses matter |
| CMS | concurrent mode failure or fragmentation | move to G1 (CMS is gone in JDK 14+) |
| ZGC / Shenandoah | the concurrent cycle couldn't keep up | more heap; Generational ZGC (JDK 21+) |

Cause names: `Allocation Failure` (heap full), `Ergonomics` (Parallel's own
sizing), `Metadata GC Threshold` (metaspace), `System.gc()` (explicit),
`G1 Compaction Pause` (G1 fallback), `Heap Dump Initiated GC` / `Heap Inspection
Initiated GC` (jmap, jcmd).

## Evacuation failure (to-space exhausted)

- More headroom: `-Xmx`, or `-XX:G1ReservePercent=15` (default 10).
- Earlier marking: `-XX:InitiatingHeapOccupancyPercent=35` (G1 also adapts it
  unless `-XX:-G1UseAdaptiveIHOP`).
- Fewer humongous objects (below).
- Don't fix the young generation size (`-Xmn`, `NewRatio`): it stops G1 from
  shrinking it under pressure.

## Humongous allocations (G1)

An object of at least half a region is allocated straight into old-generation
regions. Region size is a power of 2 from 1 MB, picked from the heap size (about
2048 regions) unless set.

- Find them: JFR's allocation-outside-TLAB events
  (`jdk.ObjectAllocationOutsideTLAB`, in the *Allocation* view) or a heap dump's
  biggest arrays; typical sources are `byte[]` for uploads and downloads, `ByteArrayOutputStream`
  buffering a whole response, big `StringBuilder` / JSON strings, large
  `ArrayList` backing arrays.
- Stream instead of buffering (`InputStream` to `OutputStream`, Jackson
  streaming), page large queries, reuse buffers.
- Or raise the region size: `-XX:G1HeapRegionSize=8m` (a power of 2).

## Metaspace

- Startup GCs: `-XX:MetaspaceSize=256m` (the first threshold; default ~21 MB).
- Keeps growing: class loader leak. In the heap dump, count instances of the
  application's class loader; look for redeploys without restart, Groovy/JS script
  engines compiling per request, CGLIB/ByteBuddy proxies created per call.
- `-XX:MaxMetaspaceSize` turns a leak into an OutOfMemoryError: set it so a leak
  fails fast instead of eating the container's memory.

## System.gc() and tool-initiated GCs

- RMI's distributed GC calls System.gc() hourly: `-Dsun.rmi.dgc.client.gcInterval=3600000000
  -Dsun.rmi.dgc.server.gcInterval=3600000000`.
- G1: `-XX:+ExplicitGCInvokesConcurrent` makes the call start a concurrent cycle
  instead of a Full GC.
- `-XX:+DisableExplicitGC` ignores the calls; risky with heavy direct ByteBuffer
  use (Netty, NIO), which calls System.gc() to free native memory.
- `Heap Inspection Initiated GC`: something runs `jmap -histo` or `jcmd
  GC.class_histogram` (a monitoring agent or a cron job).

## ZGC allocation stalls / Shenandoah degenerated GC

- More heap: the concurrent collector needs room for what the application
  allocates during one GC cycle.
- JDK 21+: `-XX:+UseZGC -XX:+ZGenerational` (default from JDK 23), which collects
  young objects far more cheaply.
- `-XX:ConcGCThreads` higher if the host has spare CPU.
- Check the live set isn't growing (a leak looks like stalls on ZGC).

## GC threads waited for CPU (real much greater than user + sys)

- Containers: the JVM sizes GC threads from the CPU limit; a low limit with
  bursty GC work gets throttled by the CFS quota. Check
  `container_cpu_cfs_throttled_seconds_total` in the metrics. Set
  `-XX:ActiveProcessorCount=<limit>` and `-XX:ParallelGCThreads=<limit>`, or raise
  the CPU limit.
- Swapping: the JVM's memory (heap + metaspace + threads + direct memory) is above
  the machine's free RAM or the container limit. Lower `-Xmx` or raise the limit.
- High sys time: transparent huge pages (`echo madvise >
  /sys/kernel/mm/transparent_hugepage/enabled`), or the heap being touched for the
  first time (`-XX:+AlwaysPreTouch`).

## Young GCs too frequent or too long

- Frequent: allocation rate is high. Profile allocations (JFR:
  `jcmd <pid> JFR.start duration=60s filename=/tmp/app.jfr`, then the
  *Allocation* view) and remove churn in hot paths: logging string building,
  boxing in collections, regex compilation per call.
- Long: many surviving objects get copied. Check caches that hold short-lived
  data; `-Xlog:gc+phases=debug` shows which phase dominates (Object Copy: survivors;
  Scan Heap Roots / Update RS: references from old to young).
