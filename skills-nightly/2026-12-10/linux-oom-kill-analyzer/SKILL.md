---
name: linux-oom-kill-analyzer
description: Explains Linux OOM kills from dmesg, journalctl -k, syslog or kern.log, systemd-oomd and earlyoom lines, and kubectl describe pod output. For each kill it says whether a Kubernetes container, Docker container or systemd service hit its own memory limit (with the pod UID, QoS class and container ID decoded from the cgroup path) or the whole machine ran out, and who held the memory - processes, a pool of PHP-FPM or Apache workers, kernel slab, tmpfs and shared memory, or unused huge pages. Flags restart loops with the time between kills, databases and sshd killed in place of the real culprit, victims chosen because of oom_score_adj, fragmentation, and a JVM -Xmx equal to the container limit, then gives the limit, runtime or sysctl change to make. Use when a process, container or pod is "Killed", exits with code 137, shows OOMKilled, or the log says "Out of memory: Killed process".
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Linux OOM Kill Analyzer

`scripts/oom_analyzer.py` reads kernel logs and explains each out-of-memory kill: where the limit
was, who used the memory, and what to change. It needs Python 3.8+ and nothing else, and makes no
network calls.

## What to ask the user for

The kernel log covering the kill, in any of these forms (several files at once are fine):

```bash
sudo dmesg -T > dmesg.txt                              # since boot; wall-clock times
sudo journalctl -k --since "2 days ago" > kernel.log   # survives reboots if the journal is persistent
sudo grep -h -i -B2 -A60 "invoked oom-killer" /var/log/syslog* /var/log/messages* /var/log/kern.log* > oom.log
journalctl -u systemd-oomd -u earlyoom > userspace.log # desktop or Fedora/Ubuntu with systemd-oomd
kubectl describe pod <pod> -n <namespace> > pod.txt    # for an OOMKilled pod
```

For a Kubernetes pod, the kernel log comes from the node the pod ran on (`kubectl get pod -o wide`).
Rotated `.gz` files can be passed as they are.

## Steps

1. Run:

   ```bash
   python3 scripts/oom_analyzer.py kernel.log
   python3 scripts/oom_analyzer.py kernel.log pod.txt
   ```

   `--json` gives machine-readable output. Exit code: 0 = no process was killed, 1 = kills found,
   2 = input not recognised.
2. Read the **Verdict**, then the events table. **Type** says what ran out:
   - `limit`: a container or service hit its own memory limit (cgroup). The machine was fine.
   - `machine`: the whole machine ran out. The table below the findings shows where the memory was.
   - `systemd-oomd` / `earlyoom`: a user-space daemon killed early, on memory pressure.
3. Read the findings from the top. Errors say what ran out; warnings say why or what made it worse
   (a worker pool too big, kernel slab, tmpfs, huge pages, a restart loop, the wrong victim).
4. Apply the **Fix** for the first error, then the warnings. For a `limit` kill, decide first whether
   the limit is too low for normal peak use or the app leaks: the restart-loop finding and the
   memory graph between kills tell them apart.
5. Verify after the change: watch memory (`kubectl top pod`, `docker stats`, `systemctl status`,
   `free -m`) through the busy period, and run the script on new logs. No new kills should appear.

## What to tell the user

- What was killed, how many times, and whether it hit its own limit or the machine ran out.
- Who held the memory, in sizes (the biggest programs, or the kernel / tmpfs share), not only who
  was killed. Say plainly when the victim was a database that was simply the biggest process.
- The exact change: the limit value and where it is set, the runtime flag (-Xmx,
  --max-old-space-size, pm.max_children), or the sysctl. Do not only say "add more RAM".

## Limits

- It reads what the kernel printed. Kills that were not logged (log rotated away, ring buffer
  overwritten) cannot be found: use `journalctl -k` with a persistent journal.
- Page sizes are taken as 4 KiB for the Mem-Info and task tables; arm64 systems with 16 or 64 KiB
  pages show those tables too small.
- Pod names are not in the kernel log, only pod UIDs; the fix shows the kubectl command that maps
  the UID to a name.
- The binary journal is not read; export text with `journalctl -k`.
- It explains the kill, not the leak: finding which code holds the memory needs a profiler or heap
  dump for that runtime.

Kernel message formats, cgroup paths, oom_score_adj and per-runtime memory settings are in
`references/oom.md`.
