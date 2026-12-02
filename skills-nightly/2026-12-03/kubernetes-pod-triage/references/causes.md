# Causes and fixes

## Exit codes

| Code | Meaning | Usual cause |
|---|---|---|
| 0 | Exited normally | The main process isn't long-running (daemon mode, `&`), or it's a one-off task that belongs in a Job |
| 1, 2 | Application error | Read `kubectl logs --previous`: config, a dependency, a crash |
| 126 | Not executable | Missing `chmod +x`, wrong shebang |
| 127 | Command not found | Typo in command/args, binary missing from a slim image |
| 137 | SIGKILL | OOMKilled (if the reason says so), a liveness probe, or no exit within the grace period |
| 139 | Segfault | Native library crash, wrong base image or architecture |
| 143 | SIGTERM | Kubernetes stopped it: rollout, probe, eviction, scale-down |

## Memory (OOMKilled)

The container's memory limit is a hard cap; going over it kills the process. Make the
runtime respect it:

```yaml
env:
  - name: JAVA_TOOL_OPTIONS
    value: "-XX:MaxRAMPercentage=75"         # JVM heap from the container limit
  - name: NODE_OPTIONS
    value: "--max-old-space-size=384"         # MiB, below a 512Mi limit
resources:
  requests: {memory: 512Mi}
  limits:   {memory: 512Mi}
```

## Probes

- **liveness**: failing kills and restarts the container. Keep it cheap and
  independent of databases and other services.
- **readiness**: failing removes the pod from Service endpoints (no traffic). It can
  check dependencies.
- **startup**: holds off the other two until the app has started. Use it instead of
  a long `initialDelaySeconds`.
- `timeoutSeconds` defaults to 1 s. A CPU limit of a few hundred millicores throttles
  JVM and Node apps enough to miss it, especially during start-up.
- `connection refused`: nothing listening yet, wrong port, or bound to 127.0.0.1.

## Images

```bash
kubectl create secret docker-registry regcred -n <ns> \
  --docker-server=<registry> --docker-username=<user> --docker-password=<token>
```

```yaml
spec:
  imagePullSecrets:
    - name: regcred
```

Architecture: `docker buildx build --platform linux/amd64,linux/arm64 -t <image> --push .`

## Secrets and ConfigMaps

They belong to one namespace. `kubectl get secret <name> -n <ns> -o jsonpath='{.data}'`
shows which keys exist. Values must be base64 of the raw value with no trailing
newline (`echo -n`).

## Scheduling

- `Insufficient cpu/memory`: requests are what the scheduler reserves. Set them to
  real usage (`kubectl top pod`), not to the limit, unless you want Guaranteed QoS.
- Taints: control-plane nodes are tainted on purpose. For dedicated node pools, add
  the matching toleration *and* a nodeSelector.
- PVC Pending: `kubectl describe pvc` shows why (no StorageClass, no provisioner,
  zone).

## Volumes

Multi-Attach on a ReadWriteOnce volume during rollouts:

```yaml
strategy:
  type: Recreate
```

or a StatefulSet, or a ReadWriteMany storage class (NFS, EFS, Filestore).

## Evictions

The kubelet evicts BestEffort and over-request Burstable pods first when a node runs
short of memory or disk. Set requests, limit ephemeral storage
(`resources.limits.ephemeral-storage`), and log to stdout.
