---
name: kubernetes-pod-triage
description: Finds why Kubernetes pods crash, stay Pending, or never become Ready from saved kubectl output, offline and without cluster access, then gives the fix. Reads `kubectl describe pod` (one pod or a whole namespace) and the previous container's logs, and names the cause: OOMKilled and memory limits, CrashLoopBackOff by exit code, image pull failures (wrong tag, missing imagePullSecret, arm64/amd64 mismatch, Docker Hub rate limit), missing Secrets/ConfigMaps/keys, scheduling failures (requests, taints, affinity, PVCs), Multi-Attach volume errors, liveness/readiness/startup probe failures with CPU throttling, and evictions. Use when the user pastes kubectl output, a CI deploy log, or says a pod is in CrashLoopBackOff, ImagePullBackOff, Pending or not Ready.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Kubernetes Pod Triage

`kubectl describe pod` already holds the answer for most broken pods, spread over
container states, exit codes, limits and the events table. This skill reads it (no
cluster access needed, so it works on output a teammate or CI job saved), names the
cause, and gives the YAML or command that fixes it.

## What you need

```bash
kubectl describe pod <pod> -n <namespace> > describe.txt        # one pod
kubectl describe pods -n <namespace> > describe.txt             # or every pod in the namespace
kubectl logs <pod> -n <namespace> --previous > previous.log     # the crashed container's logs, if it crashed
```

If the user can't run kubectl, the same text from Lens, k9s, a CI deploy log or a
support ticket works.

## Steps

1. Run the triage (Python 3.8+, standard library only; it only reads the files):

   ```bash
   python3 scripts/k8s_triage.py describe.txt --logs previous.log
   ```

   Several describe files, or one file with many pods, give a summary table first.
   `--json` for machine-readable output. Exit code 1 means a pod has a problem.

2. Read each pod's **Verdict** and the finding under it: the evidence lines (state,
   exit code, events), the fix, a YAML snippet where one helps, and the next command
   to run. `references/causes.md` explains each cause and the less obvious fixes.

3. Find the fix in the user's files (Deployment/StatefulSet YAML, Helm values,
   Kustomize patches, the Dockerfile for image problems) and make it there. Never
   suggest `kubectl edit` on a live object as the fix: the next deploy overwrites it.

4. If the verdict is an application error (exit 1, no clear log signal), ask for the
   previous logs, or read them if given, and debug the app's startup.

5. Say how to confirm: `kubectl rollout status deployment/<name> -n <ns>` and
   `kubectl get pods -n <ns> -w` until the pod is Ready with no new restarts.

## Output

Per broken pod: the cause in one sentence, the evidence, the change to the manifest
or image, and the command to confirm. For many pods, group them by cause.

## Limits

- It reads what kubectl printed. Node-level problems (disk pressure, network plugin,
  kubelet) only show through their events; check `kubectl describe node` for those.
- Exit codes say how a process died, not why: an application error needs its logs.
- Old events expire after about an hour; describe the pod soon after the failure.
