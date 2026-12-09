# Linux OOM reference

## What the kernel prints for one kill

```
java invoked oom-killer: gfp_mask=0xcc0(GFP_KERNEL), order=0, oom_score_adj=968   who asked for memory
CPU: 3 PID: ... Comm: java ...  Call Trace: ...                                    stack of that request
memory: usage 1048576kB, limit 1048576kB, failcnt 412                               only for a cgroup limit
Memory cgroup stats for /kubepods.slice/...:  anon / file / kernel / shmem ...      what is inside the limit
Mem-Info: active_anon:... slab_unreclaimable:... shmem:... free:...                 whole machine, in pages
Free swap = 0kB / Total swap = 0kB / N pages RAM
Tasks state (memory values in pages):  [pid] uid tgid total_vm rss ... oom_score_adj name
oom-kill:constraint=CONSTRAINT_MEMCG,...,oom_memcg=...,task_memcg=...,task=java,pid=...
Memory cgroup out of memory: Killed process 48211 (java) total-vm:..., anon-rss:..., file-rss:..., shmem-rss:...
oom_reaper: reaped process 48211 (java), now anon-rss:0kB, ...
```

- `constraint=CONSTRAINT_MEMCG` or `Memory cgroup out of memory`: a cgroup limit was hit.
- `constraint=CONSTRAINT_NONE` or `Out of memory: Killed process`: the whole machine ran out.
- `CONSTRAINT_CPUSET` / `CONSTRAINT_MEMORY_POLICY`: only some NUMA nodes were allowed.
- Kernels before 4.19 print `Task in X killed as a result of limit of Y` and
  `Kill process N (name) score S or sacrifice child`.
- The task table's `rss` and the Mem-Info counters are in pages (4 KiB on x86_64).

## Who gets killed

The kernel kills the process with the highest badness: its RSS + swap + page tables, plus
`oom_score_adj` x (total memory / 1000). `oom_score_adj` runs from -1000 (never kill) to 1000.

| Who sets it | Value |
|---|---|
| systemd `OOMScoreAdjust=` | any; sshd and journald often negative |
| Kubernetes Guaranteed pod | -997 |
| Kubernetes Burstable pod | 2 to 999, higher for a smaller memory request |
| Kubernetes BestEffort pod | 1000 |
| kubelet, container runtime | -999 |

Check a live process: `cat /proc/<pid>/oom_score /proc/<pid>/oom_score_adj`.

## Cgroup paths

| Path | Meaning |
|---|---|
| `/system.slice/nginx.service` | systemd service; limit is `MemoryMax=` |
| `/system.slice/docker-<64 hex>.scope`, `/docker/<64 hex>` | Docker container (cgroup v2 / v1) |
| `/kubepods.slice/kubepods-burstable.slice/kubepods-burstable-pod<uid with _>.slice/cri-containerd-<id>.scope` | Kubernetes container, systemd driver |
| `/kubepods/burstable/pod<uid>/<id>` | Kubernetes container, cgroupfs driver |
| `/kubepods/pod<uid>/...` (no QoS part) | Guaranteed pod |
| `/user.slice/user-1000.slice/session-3.scope` | login session |
| `/` | no limit: the whole machine |

Map a pod UID to a name:
`kubectl get pods -A -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,UID:.metadata.uid | grep <uid>`.
Map a container ID: `crictl ps -a | grep <12 hex>` or `docker ps -a --no-trunc | grep <12 hex>`.

## Where limits are set

| Runtime | Limit |
|---|---|
| Kubernetes | `resources.limits.memory`; OOMKilled shows in `kubectl describe pod`, exit code 137 |
| Docker | `docker run --memory 512m`; compose `mem_limit` or `deploy.resources.limits.memory` |
| systemd | `MemoryMax=` (hard), `MemoryHigh=` (throttle and reclaim first), via `systemctl edit <unit>` |
| cgroup v2 file | `/sys/fs/cgroup/<path>/memory.max`, events in `memory.events` (`oom_kill N`) |

## Runtime settings that must fit inside the limit

| Runtime | Setting |
|---|---|
| Java 10+ / 8u191+ | `-XX:MaxRAMPercentage=70`; an `-Xmx` equal to the limit leaves no room for metaspace, threads, direct buffers |
| Node.js | `--max-old-space-size=<MB>` about 75% of the limit |
| .NET | `DOTNET_GCHeapHardLimitPercent` |
| PHP-FPM | `pm.max_children` x average worker RSS < memory for PHP; `pm.max_requests` |
| Apache prefork | `MaxRequestWorkers` x process RSS |
| gunicorn / Celery | fewer workers; `--max-requests`, `--max-tasks-per-child` |
| PostgreSQL | `shared_buffers` + `work_mem` x active queries; `max_connections`, use a pooler |
| MySQL / MariaDB | `innodb_buffer_pool_size` 50-60% of available memory, plus per-connection buffers |
| Redis | `maxmemory` with `maxmemory-policy` |
| MongoDB | `storage.wiredTiger.engineConfig.cacheSizeGB` |

## Memory that killing processes does not free

- **Unreclaimable slab** (`SUnreclaim` in /proc/meminfo): kernel objects. `slabtop -o -s c` shows
  which cache; a growing `kmalloc-*` often means a driver leak.
- **Shmem / tmpfs**: files in /dev/shm, /run, tmpfs /tmp, SysV shared memory, and database shared
  buffers. `df -h -t tmpfs`, `ipcs -m`.
- **Huge pages** reserved with `vm.nr_hugepages`, used or not. `grep Huge /proc/meminfo`.

## Fragmentation

`order=N` asks for 2^N contiguous pages (order 4 = 64 KiB). An OOM or `page allocation failure` at
order 3+ while plenty of memory is free means fragmentation. Check `/proc/buddyinfo`; raise
`vm.min_free_kbytes`, or compact with `echo 1 > /proc/sys/vm/compact_memory`.

## User-space killers

- **systemd-oomd** (Fedora, Ubuntu 22.04+ desktops): kills a whole cgroup when memory pressure
  (PSI) or swap use passes `ManagedOOMMemoryPressureLimit=` / `ManagedOOMSwap=`. Logs
  `Killed <cgroup> due to memory pressure ...`.
- **earlyoom**: kills when available RAM and swap fall below `-m` / `-s` percent; `--avoid` and
  `--prefer` steer the choice.
