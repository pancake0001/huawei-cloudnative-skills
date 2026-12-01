# kubectl cce Usage

If kubectl or the plugin is missing, use `huawei-cloud-kubectl-cce-installer`. The plugin targets one CCE cluster at a time.

```bash
kubectl cce --cluster-id "$CLUSTER_ID" --region "$REGION" --project-id "$PROJECT_ID" get pod "$POD_NAME" -n "$NAMESPACE"
```

The cluster ID, region and project ID must be passed to the plugin. The Python entry point resolves a missing project ID with `hcloud IAM KeystoneListProjects` for the region and requires a unique result. It accepts AK/SK and an optional security token through CLI flags or `HW_ACCESS_KEY`, `HW_SECRET_KEY` and `HW_SECURITY_TOKEN`; an hcloud profile alone is not supported. Never log credential values. CLI credential flags may be visible to other processes.

If an upstream x509 error occurs, retry only when appropriate for the environment by adding `--insecure-upstream-tls` to the Python entry point. It passes `--cce-insecure-upstream-tls=true` to the plugin, disabling upstream TLS certificate verification and carrying a security risk. Changes require a new preview and confirmation.

Avoid `-A` and `--all-namespaces`; query namespaced resources in an explicit namespace. Do not use this plugin as a substitute for UCS federation access.
