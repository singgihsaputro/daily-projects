#!/usr/bin/env python3
"""Find why Kubernetes pods crash, hang in Pending, or never get Ready, from saved kubectl output.

Reads `kubectl describe pod` output (one pod or many) and, optionally, the previous
container's logs, and names the cause: OOMKilled, CrashLoopBackOff by exit code,
image pull failures (wrong tag, credentials, CPU architecture, rate limits),
missing Secrets/ConfigMaps, scheduling failures (resources, taints, affinity, PVCs),
volume attach errors, liveness/readiness/startup probe failures, and evictions,
each with the fix.

Usage:
    python3 k8s_triage.py DESCRIBE.txt [DESCRIBE.txt ...] [--logs previous.log ...] [--json]

    kubectl describe pod <pod> -n <ns> > describe.txt
    kubectl logs <pod> -n <ns> --previous > previous.log

Offline: no cluster access, standard library only. Reads the files and writes a
report to stdout. Exit code 1 when a pod has a problem, 2 when the input isn't
kubectl describe output.
"""
import argparse
import json
import re
import sys

TOP = re.compile(r"^([A-Z][A-Za-z -]*?):\s*(.*)$")
CONTAINER = re.compile(r"^  ([a-z0-9][a-z0-9.-]*):\s*$")
PROP = re.compile(r"^    ([A-Z][A-Za-z ]*?):\s*(.*)$")
SUBPROP = re.compile(r"^      ([A-Za-z][A-Za-z ]*?):\s*(.*)$")
EVENT = re.compile(r"^  (Normal|Warning)\s{2,}(\S+)\s{2,}(.+?)\s{2,}(\S.*?)\s{2,}(.*)$")
EXIT_CODES = {
    0: "exited normally (exit 0)", 1: "application error (exit 1)", 2: "misuse of a shell command or app error (exit 2)",
    126: "command found but not executable (exit 126)", 127: "command not found (exit 127)",
    134: "aborted, SIGABRT (exit 134)", 137: "killed with SIGKILL (exit 137)", 139: "segmentation fault, SIGSEGV (exit 139)",
    143: "stopped with SIGTERM (exit 143)",
}

LOG_SIGNALS = [
    ("memory", re.compile(r"OutOfMemoryError|JavaScript heap out of memory|MemoryError|Cannot allocate memory|fatal error: runtime: out of memory"),
     "The process ran out of memory inside the container."),
    ("dns", re.compile(r"UnknownHostException|ENOTFOUND|EAI_AGAIN|Name or service not known|no such host|could not translate host name|Temporary failure in name resolution", re.I),
     "A host name doesn't resolve. Use the Service name (svc or svc.namespace.svc.cluster.local), check it exists in the right namespace, and check typos in the config."),
    ("refused", re.compile(r"Connection refused|ECONNREFUSED|connect: connection refused", re.I),
     "A dependency (database, cache, another service) isn't accepting connections: it isn't running yet, the port is wrong, or a NetworkPolicy blocks it. Make the app retry on start instead of exiting."),
    ("auth", re.compile(r"password authentication failed|Access denied for user|authentication failed|invalid credentials|NOAUTH|WRONGPASS", re.I),
     "Credentials are wrong: check the Secret's values (base64-decoded, no trailing newline) and which key the Deployment reads."),
    ("env", re.compile(r"(environment variable|env var)[^\n]{0,60}(not set|is required|missing|undefined)|KeyError: '[A-Z][A-Z0-9_]+'|Could not resolve placeholder '[^']+'", re.I),
     "A required setting is missing: add the env var (from a ConfigMap or Secret) to the container spec."),
    ("permission", re.compile(r"Permission denied|EACCES|Operation not permitted", re.I),
     "The container user can't read or write a path: fix file ownership in the image, use fsGroup in securityContext, or mount a writable volume."),
    ("readonly", re.compile(r"Read-only file system", re.I),
     "readOnlyRootFilesystem is on and the app writes to disk: mount an emptyDir at the path it writes to (/tmp, cache folders)."),
    ("port", re.compile(r"address already in use|EADDRINUSE|bind: address", re.I),
     "Two processes want the same port (a sidecar, or the app started twice). Change one of the ports."),
    ("missing-code", re.compile(r"ModuleNotFoundError|Cannot find module|ClassNotFoundException|NoClassDefFoundError|ImportError|cannot open shared object file"),
     "Code or a library is missing from the image: the build copied the wrong files, or dependencies weren't installed in the final stage."),
    ("arch", re.compile(r"exec format error", re.I),
     "The image was built for another CPU architecture (often arm64 from an Apple Silicon Mac, running on amd64 nodes). Build with --platform linux/amd64 or a multi-arch image."),
    ("crash", re.compile(r"^panic:|Traceback \(most recent call last\)|Exception in thread \"main\"|Unhandled exception|UnhandledPromiseRejection|FATAL", re.M),
     "The app crashed at startup; the lines around this one show where."),
]


def new_pod(name):
    return {"name": name, "namespace": None, "node": None, "status": None, "reason": None, "message": None,
            "containers": [], "init_containers": [], "events": [], "conditions": {}}


def new_container(name, init):
    return {"name": name, "init": init, "image": None, "state": None, "state_reason": None, "state_message": None,
            "last_state": None, "last_reason": None, "exit_code": None, "last_message": None, "ready": None,
            "restarts": 0, "limits": {}, "requests": {}, "liveness": None, "readiness": None, "startup": None}


def parse(text):
    pods, pod, section, container, prop = [], None, None, None, None
    for raw in text.splitlines():
        line = raw.rstrip()
        m = re.match(r"^Name:\s+(\S+)", line)
        if m:
            pod = new_pod(m.group(1))
            pods.append(pod)
            section, container, prop = None, None, None
            continue
        if pod is None:
            continue
        if not line.startswith(" "):
            m = TOP.match(line)
            if m:
                key, value = m.group(1), m.group(2).strip()
                section = key
                container, prop = None, None
                if key == "Namespace":
                    pod["namespace"] = value
                elif key == "Node":
                    pod["node"] = value.split("/")[0] if value and value != "<none>" else None
                elif key == "Status":
                    pod["status"] = value
                elif key == "Reason":
                    pod["reason"] = value
                elif key == "Message":
                    pod["message"] = value
            continue
        if section in ("Containers", "Init Containers"):
            m = CONTAINER.match(line)
            if m:
                container = new_container(m.group(1), section == "Init Containers")
                (pod["init_containers"] if container["init"] else pod["containers"]).append(container)
                prop = None
                continue
            if container is None:
                continue
            m = PROP.match(line)
            if m:
                prop, value = m.group(1), m.group(2).strip()
                if prop == "Image":
                    container["image"] = value
                elif prop == "State":
                    container["state"] = value
                elif prop == "Last State":
                    container["last_state"] = value
                elif prop == "Ready":
                    container["ready"] = value == "True"
                elif prop == "Restart Count":
                    container["restarts"] = int(value) if value.isdigit() else 0
                elif prop in ("Liveness", "Readiness", "Startup"):
                    container[prop.lower()] = value
                continue
            m = SUBPROP.match(line)
            if m and prop:
                key, value = m.group(1), m.group(2).strip()
                if prop == "State":
                    if key == "Reason":
                        container["state_reason"] = value
                    elif key == "Message":
                        container["state_message"] = value
                    elif key == "Exit Code" and value.isdigit() and container["state"] == "Terminated":
                        container["exit_code"] = int(value)
                elif prop == "Last State":
                    if key == "Reason":
                        container["last_reason"] = value
                    elif key == "Exit Code" and value.isdigit():
                        container["exit_code"] = int(value)
                    elif key == "Message":
                        container["last_message"] = value
                elif prop in ("Limits", "Requests"):
                    container[prop.lower()][key] = value
            continue
        if section == "Conditions":
            m = re.match(r"^  (\w+)\s+(True|False)\s*$", line)
            if m:
                pod["conditions"][m.group(1)] = m.group(2) == "True"
            continue
        if section == "Events":
            m = EVENT.match(line)
            if m:
                pod["events"].append({"type": m.group(1), "reason": m.group(2), "age": m.group(3).strip(),
                                      "from": m.group(4).strip(), "message": m.group(5).strip()})
            elif pod["events"] and line.startswith("    ") and not line.strip().startswith("----"):
                pod["events"][-1]["message"] += " " + line.strip()
    return pods


def events(pod, *reasons, contains=None):
    out = [e for e in pod["events"] if (not reasons or e["reason"] in reasons)]
    if contains:
        out = [e for e in out if re.search(contains, e["message"], re.I)]
    return out


def count_of(event):
    m = re.search(r"\(x(\d+) over", event["age"])
    return int(m.group(1)) if m else 1


def mem_bytes(v):
    m = re.match(r"^(\d+(?:\.\d+)?)(Ki|Mi|Gi|Ti|k|M|G|T)?$", v or "")
    if not m:
        return None
    mult = {"Ki": 2 ** 10, "Mi": 2 ** 20, "Gi": 2 ** 30, "Ti": 2 ** 40, "k": 10 ** 3, "M": 10 ** 6, "G": 10 ** 9,
            "T": 10 ** 12, None: 1}[m.group(2)]
    return float(m.group(1)) * mult


def millicores(v):
    if not v:
        return None
    return float(v[:-1]) if v.endswith("m") else float(v) * 1000


def diagnose(pod, logs_text=None):
    """Returns findings: [{severity, title, evidence[], fix, snippet?, next[]}]."""
    F = []

    def add(severity, title, evidence, fix, snippet=None, next_cmds=None):
        F.append({"severity": severity, "title": title, "evidence": [e for e in evidence if e], "fix": fix,
                  "snippet": snippet, "next": next_cmds or []})

    ns = pod["namespace"] or "default"
    name = pod["name"]
    logs_cmd = "kubectl logs %s -n %s --previous" % (name, ns)

    # Eviction.
    if pod["reason"] == "Evicted" or (pod["status"] == "Failed" and "low on resource" in (pod["message"] or "")):
        res = re.search(r"low on resource: ([\w-]+)", pod["message"] or "")
        add("error", "Evicted: the node ran low on %s" % (res.group(1) if res else "a resource"), [pod["message"]],
            "The kubelet evicts pods that use more than they request when a node runs short. Set requests close to "
            "real usage (and limits for memory and ephemeral-storage), write logs to stdout instead of files, and "
            "clean up temp files. Evicted pods stay listed until deleted: "
            "kubectl delete pod --field-selector=status.phase=Failed -n %s" % ns)

    # Scheduling.
    for e in events(pod, "FailedScheduling")[-1:]:
        msg = e["message"]
        reasons = []
        res = sorted(set(r.rstrip(".") for r in re.findall(r"Insufficient ([\w./-]+)", msg)))
        if res:
            reqs = {k: v for c in pod["containers"] for k, v in c["requests"].items()}
            reasons.append("No node has enough free %s for the pod's requests (%s). Lower the requests to what the app "
                           "uses, add nodes or let the cluster autoscaler add them, or free capacity."
                           % (" and ".join(res), ", ".join("%s %s" % kv for kv in reqs.items()) or "requests not shown"))
        if "untolerated taint" in msg or "had taint" in msg:
            taints = sorted(set(re.findall(r"taint \{([^}]*)\}", msg)))
            reasons.append("Some nodes have taints the pod doesn't tolerate (%s). Normal for control-plane nodes; for "
                           "others add a matching toleration, or remove the taint." % ", ".join(t.strip() for t in taints))
        if "didn't match Pod's node affinity/selector" in msg or "node(s) didn't match node selector" in msg:
            reasons.append("No node matches the pod's nodeSelector / nodeAffinity. Check the labels on nodes "
                           "(kubectl get nodes --show-labels) against the pod spec.")
        if "unbound immediate PersistentVolumeClaims" in msg:
            reasons.append("A PersistentVolumeClaim isn't bound: check kubectl get pvc -n %s (wrong storageClassName, "
                           "no provisioner, or no matching PV)." % ns)
        if "volume node affinity conflict" in msg:
            reasons.append("The pod's volume lives in another zone than the nodes that fit. Use a StorageClass with "
                           "volumeBindingMode: WaitForFirstConsumer, or schedule the pod into the volume's zone.")
        if "Too many pods" in msg:
            reasons.append("Nodes are at their max pod count. Add nodes or raise maxPods.")
        if "didn't match pod anti-affinity" in msg or "didn't satisfy existing pods anti-affinity" in msg:
            reasons.append("Pod anti-affinity rules leave no node: more replicas than nodes, or the rule is required "
                           "where preferred would do.")
        cmds = ["kubectl describe nodes | grep -A8 'Allocated resources'"]
        if "PersistentVolumeClaim" in msg or "volume" in msg:
            cmds.append("kubectl get pvc -n %s" % ns)
        add("error", "Pending: the scheduler can't place the pod", [msg],
            " ".join(reasons) or "Read the scheduler message above for each node group.", next_cmds=cmds)

    for c in pod["init_containers"] + pod["containers"]:
        label = ("init container " if c["init"] else "container ") + c["name"]
        reason = c["state_reason"] or ""
        # Image pulls.
        if reason in ("ErrImagePull", "ImagePullBackOff", "InvalidImageName"):
            msgs = [e["message"] for e in events(pod, "Failed", contains=r"pull|image")]
            text = " ".join(msgs) + " " + (c["state_message"] or "")
            if re.search(r"no match for platform|no matching manifest for", text, re.I):
                why = ("The image has no build for the node's CPU architecture (typically built on an arm64 Mac, nodes "
                       "are amd64). Build and push with docker buildx build --platform linux/amd64,linux/arm64 ...")
            elif re.search(r"unauthorized|authentication required|denied|forbidden|pull access denied", text, re.I):
                why = ("The registry refused the pull: the image is private and the pod has no working imagePullSecret "
                       "(or the repository name is wrong). Create a docker-registry Secret in namespace %s and reference "
                       "it in imagePullSecrets, or attach it to the ServiceAccount." % ns)
            elif re.search(r"not found|manifest unknown|repository does not exist|NotFound", text, re.I):
                why = "The image name or tag doesn't exist in the registry. Check the tag was pushed (and its spelling)."
            elif re.search(r"toomanyrequests|rate limit", text, re.I):
                why = ("Docker Hub's pull rate limit. Authenticate pulls with an imagePullSecret, or mirror the image to "
                       "your own registry.")
            elif re.search(r"x509|certificate", text, re.I):
                why = "The node doesn't trust the registry's TLS certificate. Use a valid certificate or configure the CA on the nodes."
            elif re.search(r"i/o timeout|dial tcp|no such host|connection refused|context deadline exceeded", text, re.I):
                why = "The node can't reach the registry: DNS, firewall, proxy or private-network routing."
            else:
                why = "The pull failed; the event message above has the registry's answer."
            detail = [m for m in msgs if m.startswith("Failed to pull")] or msgs
            add("error", "%s can't pull its image" % label, [c["image"]] + detail[-1:], why,
                next_cmds=["kubectl get events -n %s --field-selector involvedObject.name=%s" % (ns, name)])
            continue
        if reason == "CreateContainerConfigError":
            msgs = [e["message"] for e in events(pod, "Failed", contains=r"secret|configmap|key")] + [c["state_message"]]
            text = " ".join(m for m in msgs if m)
            m = re.search(r'(secret|configmap) "([^"]+)" not found', text, re.I)
            k = re.search(r"couldn't find key (\S+) in (Secret|ConfigMap) ([\w./-]+)", text)
            if k:
                why = "The %s %s has no key %s. Add the key, or fix the key name in the Deployment's env." % (k.group(2), k.group(3), k.group(1))
            elif m:
                why = ("The %s %s referenced in env/envFrom doesn't exist in namespace %s. Create it there (Secrets and "
                       "ConfigMaps aren't shared across namespaces), or fix the name." % (m.group(1).lower(), m.group(2), ns))
            else:
                why = "The container's env or volume config references something that doesn't exist; see the event message."
            add("error", "%s can't start: configuration error" % label, [t for t in msgs if t][-2:], why,
                next_cmds=["kubectl get secret,configmap -n %s" % ns])
            continue
        if reason in ("CreateContainerError", "RunContainerError", "StartError") or c["last_reason"] == "StartError":
            msgs = [e["message"] for e in events(pod, "Failed")] + [c["state_message"], c["last_message"]]
            text = " ".join(m for m in msgs if m)
            if "exec format error" in text:
                why = "The image was built for another CPU architecture. Build for linux/amd64 (or multi-arch)."
            elif "executable file not found" in text or "no such file or directory" in text:
                why = ("The command or entrypoint doesn't exist in the image: check command/args in the pod spec against the "
                       "image, and line endings of shell scripts (CRLF breaks #!/bin/sh).")
            elif "permission denied" in text:
                why = "The entrypoint isn't executable for the container user: chmod +x it in the Dockerfile."
            else:
                why = "The runtime couldn't start the process; see the message."
            add("error", "%s fails to start" % label, [t for t in msgs if t][-2:], why)
            continue

        crashing = reason == "CrashLoopBackOff" or c["state"] == "Terminated" or c["restarts"] >= 3
        if not crashing:
            continue
        code = c["exit_code"]
        oom = c["last_reason"] == "OOMKilled" or c["state_reason"] == "OOMKilled"
        liveness_kills = events(pod, "Unhealthy", contains=r"^Liveness probe failed") + \
            events(pod, "Killing", contains=r"failed liveness probe")
        evidence = ["State: %s%s" % (c["state"], " (%s)" % reason if reason else ""),
                    "Last State: %s (%s), exit code %s" % (c["last_state"], c["last_reason"], code) if c["last_state"] else None,
                    "Restarts: %d" % c["restarts"]]
        if oom:
            limit = c["limits"].get("memory")
            snippet = ("resources:\n  requests:\n    memory: %s\n  limits:\n    memory: %s" % (limit or "512Mi", _double(limit))
                       if limit else None)
            add("error", "%s is OOMKilled: it uses more memory than its limit (%s)" % (label, limit or "no limit set, node memory"),
                evidence + ["memory limit %s, request %s" % (limit, c["requests"].get("memory"))],
                "The kernel kills the container when it passes its memory limit. Measure real usage (kubectl top pod, "
                "metrics) and raise the limit above the peak, or fix the leak. Runtimes must fit inside the limit: JVM "
                "-XX:MaxRAMPercentage=75 (not a fixed -Xmx above the limit), Node --max-old-space-size below it, fewer "
                "worker processes for Python/PHP. Keep memory request = limit for predictable behaviour.",
                snippet, [logs_cmd, "kubectl top pod %s -n %s --containers" % (name, ns)])
        elif liveness_kills:
            add("error", "%s is restarted by its liveness probe" % label,
                evidence + [e["message"] for e in liveness_kills[-2:]],
                _probe_advice(liveness_kills, c, "liveness"), _probe_snippet(c), [logs_cmd])
        elif code == 0:
            add("error", "%s exits with code 0 and is restarted" % label, evidence,
                "The main process finishes, but the Deployment's restartPolicy is Always. Long-running servers must stay "
                "in the foreground (no daemon mode, no `&` in the start script); one-off tasks belong in a Job or CronJob.",
                next_cmds=[logs_cmd])
        else:
            what = EXIT_CODES.get(code, "exit code %s" % code if code is not None else "unknown exit code")
            fix = {126: "The command exists but isn't executable: chmod +x in the Dockerfile, or check the shebang.",
                   127: "The command in command/args or the image ENTRYPOINT doesn't exist in the image (typo, wrong path, "
                        "missing package in a slim image).",
                   137: "Killed with SIGKILL but not OOMKilled: something stopped it hard. Check probe events and node "
                        "pressure; if it didn't stop within terminationGracePeriodSeconds after SIGTERM, handle SIGTERM.",
                   139: "Segmentation fault: a native library crash, often a base-image or architecture mismatch.",
                   143: "It received SIGTERM: Kubernetes stopped it (rollout, probe, eviction). If it happens on every "
                        "start, look for a failing probe or something sending signals."}.get(
                code, "The application exits with an error at startup. The previous container's logs say why.")
            add("error", "%s crashes: %s" % (label, what), evidence, fix, next_cmds=[logs_cmd])

    # Probes that keep a running pod out of service.
    readiness = events(pod, "Unhealthy", contains=r"^Readiness probe failed")
    if readiness and not any("liveness probe" in f["title"] for f in F):
        c = next((c for c in pod["containers"] if c["readiness"]), pod["containers"][0] if pod["containers"] else None)
        add("warning", "Readiness probe failing: the pod gets no traffic", [e["message"] for e in readiness[-2:]],
            _probe_advice(readiness, c, "readiness"))
    startup = events(pod, "Unhealthy", contains=r"^Startup probe failed")
    if startup and not any("liveness probe" in f["title"] for f in F):
        add("warning", "Startup probe failing", [e["message"] for e in startup[-2:]],
            "The app doesn't answer the startup probe in time. Raise failureThreshold × periodSeconds to cover the "
            "slowest start, and check the path and port.")

    # Volumes.
    multi = events(pod, "FailedAttachVolume", contains=r"Multi-Attach")
    if multi:
        add("error", "Volume attached to another node (Multi-Attach)", [multi[-1]["message"]],
            "A ReadWriteOnce volume can be attached to one node at a time. During a rolling update the new pod lands "
            "on another node while the old pod still holds the volume. Use strategy: Recreate for single-replica "
            "Deployments with RWO volumes, a StatefulSet, or a ReadWriteMany storage class.",
            "strategy:\n  type: Recreate")
    mounts = events(pod, "FailedMount")
    if mounts:
        msg = mounts[-1]["message"]
        m = re.search(r'(secret|configmap) "([^"]+)" not found', msg, re.I)
        why = ("The %s %s mounted as a volume doesn't exist in namespace %s." % (m.group(1).lower(), m.group(2), ns) if m
               else "A volume can't be mounted: see the message (storage driver, attach timeout, or missing object).")
        add("error", "Volume can't be mounted", [msg], why)

    if logs_text:
        signals = []
        for key, rx, text in LOG_SIGNALS:
            m = rx.search(logs_text)
            if m:
                line = logs_text[logs_text.rfind("\n", 0, m.start()) + 1:logs_text.find("\n", m.end()) if logs_text.find("\n", m.end()) != -1 else len(logs_text)]
                signals.append({"signal": key, "line": line.strip()[:240], "meaning": text})
        if signals:
            F.append({"severity": "info", "title": "What the previous container's logs say",
                      "evidence": ["%s" % s["line"] for s in signals], "fix": " ".join(s["meaning"] for s in signals),
                      "snippet": None, "next": [], "signals": [s["signal"] for s in signals]})

    if not F:
        ready = all(c["ready"] for c in pod["containers"]) if pod["containers"] else False
        restarts = sum(c["restarts"] for c in pod["containers"])
        if pod["status"] == "Running" and ready:
            verdict = "healthy" if restarts == 0 else "running, %d restarts earlier" % restarts
            return F, verdict
        return F, "no known problem pattern; read the events"
    return F, F[0]["title"]


def _probe_snippet(c):
    """startupProbe + gentler livenessProbe for the container's own probe path and port."""
    m = re.search(r"http-get https?://[^:/]*:(\w+)(/\S*)", c.get("liveness") or "")
    path, port = (m.group(2), m.group(1)) if m else ("/healthz", "8080")
    port = port if not port.isdigit() else int(port)
    return ("startupProbe:\n  httpGet: {path: %s, port: %s}\n  periodSeconds: 5\n  failureThreshold: 30   # up to 150 s to start\n"
            "livenessProbe:\n  httpGet: {path: %s, port: %s}\n  timeoutSeconds: 3\n  periodSeconds: 10\n  failureThreshold: 3"
            % (path, port, path, port))


def _double(limit):
    b = mem_bytes(limit)
    if not b:
        return "1Gi"
    mi = int(b * 2 / 2 ** 20)
    return "%dGi" % (mi // 1024) if mi % 1024 == 0 else "%dMi" % mi


def _probe_advice(evts, c, kind):
    text = " ".join(e["message"] for e in evts)
    cpu = millicores((c or {}).get("limits", {}).get("cpu")) if c else None
    parts = []
    if "connection refused" in text:
        parts.append("Nothing listens on the probed port yet: the app is still starting, listens on another port, or "
                     "binds to 127.0.0.1 instead of 0.0.0.0.")
    if "context deadline exceeded" in text or "timeout" in text.lower():
        parts.append("The app answers slower than the probe's timeoutSeconds (default 1 s). Raise timeoutSeconds, and "
                     "keep the health endpoint cheap.")
        if cpu is not None and cpu <= 500:
            parts.append("The CPU limit is %dm, so a busy or starting app (JVM, Node build step) is throttled; raise it "
                         "or remove the CPU limit." % cpu)
    m = re.search(r"statuscode: (\d+)", text)
    if m:
        code = int(m.group(1))
        parts.append("The endpoint returns HTTP %d: %s" % (
            code, "wrong path or port in the probe." if code == 404 else
            "the health check reports a failure; liveness checks shouldn't fail because a database or another "
            "service is down (that restarts every pod at once)."))
    if kind == "liveness":
        parts.append("Each failed liveness probe series kills the container (exit 137) and restarts it; add a "
                     "startupProbe so slow starts aren't killed.")
    return " ".join(parts) or "See the probe message."


def analyze(texts, logs_texts=()):
    pods = []
    for t in texts:
        pods += parse(t)
    logs = "\n".join(logs_texts) if logs_texts else None
    out = []
    for p in pods:
        findings, verdict = diagnose(p, logs if len(pods) == 1 else None)
        out.append({"pod": p["name"], "namespace": p["namespace"], "status": p["status"], "node": p["node"],
                    "verdict": verdict, "findings": findings,
                    "containers": [{k: c[k] for k in ("name", "init", "image", "state", "state_reason", "last_reason",
                                                      "exit_code", "restarts", "ready", "limits", "requests")}
                                   for c in p["init_containers"] + p["containers"]]})
    warnings = []
    if logs and len(pods) > 1:
        warnings.append("Logs were given with several pods; pass one pod's describe output with its logs to use them.")
    return {"pods": out, "problems": sum(1 for p in out if any(f["severity"] in ("error", "warning") for f in p["findings"])),
            "warnings": warnings}


def to_markdown(r):
    out = ["# Kubernetes pod triage", ""]
    if len(r["pods"]) > 1:
        out += ["| Pod | Status | Verdict |", "|---|---|---|"]
        out += ["| %s/%s | %s | %s |" % (p["namespace"], p["pod"], p["status"], p["verdict"]) for p in r["pods"]]
        out.append("")
    for p in r["pods"]:
        out += ["## %s/%s" % (p["namespace"] or "default", p["pod"]), "",
                "Status: %s%s · Verdict: **%s**" % (p["status"], " on " + p["node"] if p["node"] else "", p["verdict"]), ""]
        for f in p["findings"]:
            out += ["### %s: %s" % (f["severity"].upper(), f["title"]), ""]
            out += ["- `%s`" % e for e in f["evidence"]]
            if f["evidence"]:
                out.append("")
            out += [f["fix"], ""]
            if f.get("snippet"):
                out += ["```yaml", f["snippet"], "```", ""]
            if f.get("next"):
                out += ["Next:", ""] + ["```bash\n%s\n```" % n for n in f["next"]] + [""]
    for w in r["warnings"]:
        out.append("> Note: %s" % w)
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find why Kubernetes pods fail, from saved kubectl describe output.")
    ap.add_argument("describe", nargs="+", help="files with `kubectl describe pod` output")
    ap.add_argument("--logs", nargs="*", default=[], help="`kubectl logs --previous` output for the same pod")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    texts = []
    for path in args.describe:
        with open(path, encoding="utf-8", errors="replace") as f:
            texts.append(f.read())
    logs = []
    for path in args.logs:
        with open(path, encoding="utf-8", errors="replace") as f:
            logs.append(f.read())
    r = analyze(texts, logs)
    if not r["pods"]:
        sys.stderr.write("No pods found. Pass the output of `kubectl describe pod <name> -n <namespace>`.\n")
        return 2
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if args.json else to_markdown(r))
    return 1 if r["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
