# kubectl cce Usage

If kubectl or the plugin is missing, use `huawei-cloud-kubectl-cce-installer`. The plugin targets one CCE cluster at a time. Replace the quoted placeholders below with validated values before executing; they are not shell environment variables.

```bash
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get pod "<pod-name>" -n "<namespace>"
```

The cluster ID, region and project ID must be passed to the plugin. The Python entry point resolves a missing project ID with `hcloud IAM KeystoneListProjects` for the region and requires a unique result. It accepts explicit `--ak`, `--sk`, and optional `--security_token` (or equivalent `--cli-*` flags), or uses `HW_ACCESS_KEY`, `HW_SECRET_KEY` and `HW_SECURITY_TOKEN` when explicit credentials are absent; an hcloud profile alone is not supported. Never log credential values. CLI credential flags may be visible to other processes.

The Python entry point always passes `--cce-insecure-upstream-tls=true` to the plugin. This disables upstream TLS certificate verification and carries a security risk. The `--insecure-upstream-tls` entry-point flag is retained for compatibility.

Avoid `-A` and `--all-namespaces`; query namespaced resources in an explicit namespace. Do not use this plugin as a substitute for UCS federation access.
