# Pod Observability

## Overview

Pod observability covers monitoring, logging, and interactive debugging of running workloads. These commands help diagnose health issues, view application
output, and inspect cluster resource pressure.

> **Note**: `kubectl top pods` and `kubectl top nodes` require the metrics-server addon to be installed in the cluster. On CCE, install it via
> `hcloud CCE InstallAddon` or the CCE console. If metrics-server is not installed, `top` commands will return `error: Metrics API not available`.

## Operations

| Operation      | Command                                                                                                                                        |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| List pods      | `kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get pods -n <namespace>` (add `-o wide` for node/IP, repeat bounded queries for updates)                                    |
| Pod logs       | `kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" logs <pod> -n <namespace>` (add `--tail=100` and `-c <container>` for bounded logs/sidecar) |
| Describe pod   | `kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" describe pod <pod> -n <namespace>`                                                                     |
| Events         | `kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get events -n <namespace> --sort-by='.lastTimestamp'`                                                  |
| Resource usage | `kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" top pods -n <namespace>`                                                                               |

## Advanced Debugging

| Operation     | Command                                                                            |
| ------------- | ---------------------------------------------------------------------------------- |
| Exec into pod | `kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" exec -it <pod> -n <namespace> -- sh`       |
| Port-forward  | `kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" port-forward <pod> 8080:80 -n <namespace>` |

## Common Scenarios

### Check deployment health

```bash
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get pods -n <namespace> -o wide
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" top pods -n <namespace>
```

### Debug crash loop

```bash
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get pods -n <namespace>
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" describe pod <pod> -n <namespace>
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" logs <pod> -n <namespace> --previous
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get events -n <namespace> --sort-by='.lastTimestamp'
```

### View multi-container logs

```bash
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" logs <pod> -n <namespace> -c <container>
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" logs <pod> -n <namespace> --all-containers --tail=100
```

### Check resource pressure

```bash
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" top pods -n <namespace>
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" top nodes
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" describe node <node>
```

### Interactive debugging

```bash
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" exec -it <pod> -n <namespace> -- sh
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" port-forward <pod> 8080:80 -n <namespace>
```
