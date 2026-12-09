---
name: huawei-cloud-cce-workload-manager
description: Manage Kubernetes workloads and resources in a Huawei Cloud CCE cluster using kubectl cce. Trigger for deployment, scaling, rollout, jobs, HPA, Services, configuration, storage or Pod troubleshooting in CCE.
metadata:
  tags: cce, kubernetes, workload, kubectl
---

# CCE Workload Manager

## Overview

The Python entry accepts `--domain_id <account-id>` (also `--domain-id` or `--domian_id`) and forwards it as `--cli-domain-id` to hcloud. The optional `--x_user_auth_token` is accepted and ignored; it is not used for authentication or sent to child processes.

Manage Deployments, StatefulSets, DaemonSets, Jobs, CronJobs, HPA, Services, Ingresses, ConfigMaps, Secrets, PVCs and namespaces in a single CCE cluster.
Use the bundled Python entry point for Kubernetes resource operations; it invokes `kubectl cce`. Do not acquire or use kubeconfig, invoke a Kubernetes API directly, or assume UCS federation support. UCS federation operations are outside this skill's scope.

## Prerequisites

- `kubectl`, the `kubectl-cce` plugin, `hcloud` when project or cluster lookup is needed, and suitable Huawei Cloud IAM and Kubernetes RBAC permissions.
- Use `huawei-cloud-kubectl-cce-installer` for installation and plugin usage. See [kubectl-cce.md](references/kubectl-cce.md).
- Obtain region and cluster ID from the user or conversation. Project ID can be provided or resolved using `hcloud IAM KeystoneListProjects` for the region. Never guess or select an ambiguous project.
- Provide permanent AK/SK or temporary AK/SK plus security token using `--ak`, `--sk`, and optional `--security_token`, or the equivalent `--cli-access-key`, `--cli-secret-key`, and `--cli-security-token`. If not supplied, use `HW_ACCESS_KEY`, `HW_SECRET_KEY`, and optional `HW_SECURITY_TOKEN`. Explicit credentials take priority; incomplete credentials or conflicting aliases fail. An hcloud profile alone is not supported. Never print credentials, tokens, Secret values or generated certificates. CLI credentials may be visible in process listings.

## Parameter Validation

- `region` and `cluster_id` are required. If missing or invalid, stop and request correct values; never continue against another cluster.
- Verify a standard cluster UUID through `hcloud CCE ShowCluster`. For a name, list clusters, require one exact match, convert it to a UUID, and verify the result. Stop if missing, invalid or ambiguous; never guess or select a different cluster.
- Resolve `project_id` before invoking the plugin; every `kubectl cce` command must include `--cluster-id`, `--region` and `--project-id`.
- Require an explicit namespace for namespaced resources; require the resource name for targeted reads and mutations. Never use `-A` or `--all-namespaces` for cluster-wide resource collection.
- Obtain missing required resource identifiers using scoped read-only queries and ask the user to choose where ambiguous.

## Safety

Before any change, show the exact target, action, affected resources, impact and potential cost; execute only after explicit user confirmation. This applies to create, update, scale, rollout, delete and RBAC changes. Never infer consent from a read-only request.
Avoid exposing Secret contents. Treat namespace deletion, PVC deletion and workload replacement as potentially irreversible. Do not use `--force`, `--grace-period=0`, or mass deletes without explicit authorization.
Do not rely on `--as` impersonation through `kubectl cce` for permission testing: observed requests continued to use the original identity. Use and verify an actual restricted identity instead.
The entry point disables upstream TLS certificate verification for `kubectl cce`, which carries a security risk; see [kubectl-cce.md](references/kubectl-cce.md).

## Core Commands

Use `python3 scripts/huawei-cloud.py <action>` with `--region`, `--cluster-id`, `--namespace`, `--resource` and, when applicable, `--name`. `--project-id` is optional and otherwise resolved through IAM. Explicit `--ak`, `--sk` and optional `--security_token` (or the equivalent `--cli-*` flags) override environment credentials; CLI credentials can be visible to local processes. PyYAML is required by the entry point.

| Actions | Risk | Requirements |
| --- | --- | --- |
| `list`, `get`, `logs`, `wait-ready` | R3 | `logs` requires a Pod name; `get` and `wait-ready` require a name; Secret output contains metadata only. `wait-ready` polls Deployment, StatefulSet or DaemonSet, with `--wait-seconds` from 1 to 900. |
| `locate` | R3 | Requires `--name`; omit `--resource`. Searches exact Deployment, StatefulSet and DaemonSet names in the specified namespace and returns all matches. Ask the user when more than one matches. |
| `prepare-scale` | R3 | Requires `--resource deployment` or `statefulset`, `--name`, and exactly one of `--replicas`, `--add-replicas`, or `--remove-replicas`. Reads the current desired replicas and namespace HPA targets; reports conflicts and never scales. |
| `inspect-change` | R3 | Requires `--resource`, `--name`, and `--change-action delete`, `set-image`, or `rollout-undo`. For `set-image`, also provide `--container` and `--image`. Returns bounded target details or rollout revision numbers, not confirmation. |
| `generate-manifest` | R3 | Generates one resource without applying it: `deployment` requires `--name` and `--image` (`--replicas` and `--port` optional); `service` requires `--name`, `--port`, and `--selector-app` and generates ClusterIP; `cronjob` requires `--name`, `--image`, and `--schedule` and is generated suspended. Review and complete configuration before creating. |
| `create` | R2 for ConfigMap or Namespace; R1 otherwise | One local YAML/JSON object via `--manifest`; actual workloads and cloud-backed resources may incur costs. |
| `apply`, `patch`, `scale`, `set-image`, `rollout-undo`, `cron-suspend`, `cron-resume` | R1 | Apply uses `--manifest`; patch uses `--patch-json` (never place sensitive values in arguments); scale uses `--replicas`; set-image uses `--container` and `--image`. Secret patch is unsupported. |
| `delete` | R0 | A specific resource name; deletion can cause interruption or data loss. |

All R2/R1/R0 actions must first run without `--confirm-token`. Review the redacted preview and the original manifest or patch with the user; after explicit confirmation repeat the exact request with the returned `--confirm-token`. The token is bound to the resolved target, request and credentials, expires after five minutes and can be used once. A changed request or expired token requires a new preview. Do not auto-confirm. Resource types are `deployment`, `statefulset`, `daemonset`, `job`, `cronjob`, `hpa`, `service`, `ingress`, `configmap`, `secret`, `pvc`, `pod`, `event`, and `namespace`; Pod and Event changes are not exposed. Namespace creation requires a Namespace manifest and `--namespace` matching its name.

For a relative scaling request, use `prepare-scale` first and show current and target replicas plus any HPA warning. After the user confirms, call `scale` using the returned desired count as `--replicas` and current count as `--expected-replicas`, first without and then with its confirmation token. The latter sets kubectl's `--current-replicas` precondition; if the count changed, stop and repeat the preparation and confirmation. A matching count is not a lock against other changes, and an HPA may override the result.

Failed read-only kubectl and hcloud commands reporting HTTP 429 / `TooManyRequests` retry at most three attempts with bounded backoff. Mutations are never automatically retried; if a write times out, inspect the resource before deciding the next step. Result `status=accepted` means a write request succeeded, not that the workload is ready; `wait-ready` returns `ready`, while timeout errors return `unknown`. Failures include a best-effort `error_type` and the diagnostic.

Replace the quoted placeholders with validated values from the user or conversation before running these examples. `--region`, `--cluster-id`, and `--namespace` are required; `--project-id` is optional for the Python entry point and can be passed explicitly when known. These business parameters do not require shell environment variables:

```bash
python3 scripts/huawei-cloud.py list --region "<region>" --cluster-id "<cluster-id>" --namespace "<namespace>" --resource deployment
python3 scripts/huawei-cloud.py logs --region "<region>" --cluster-id "<cluster-id>" --namespace "<namespace>" --resource pod --name "<pod-name>" --tail 100
python3 scripts/huawei-cloud.py locate --region "<region>" --cluster-id "<cluster-id>" --namespace "<namespace>" --name "<app-name>"
python3 scripts/huawei-cloud.py prepare-scale --region "<region>" --cluster-id "<cluster-id>" --namespace "<namespace>" --resource deployment --name "<app-name>" --add-replicas 2
```

For creation, `generate-manifest` returns a JSON manifest in its response; it does not write a file or create a Kubernetes resource. Review and complete the manifest, including resource requests and limits, before passing it as a single-resource local file to the existing `create` or `apply` flow. A generated Service uses the explicitly supplied `--selector-app` value for the `app` selector and uses the same service and target port; verify that these match the intended workload. The generator does not create Secrets, PVCs, public-facing Services, or Ingresses.

For confirmed changes, select the corresponding task reference below. Its raw commands illustrate Kubernetes semantics only; execute supported actions through the Python entry point, never directly. Review the exact manifest and namespace before applying. Check rollout and resource status afterwards; an accepted API request does not prove workload readiness or traffic flow.

Create and apply pass `--validate=false` by default because the plugin cannot retrieve OpenAPI. Client-side schema validation is disabled; review the manifest before confirmation, rely on server-side admission, and verify the resulting resource. `--allow-unvalidated` remains accepted for compatibility.

Do not use watch-based commands or flags, including `rollout status`, `--watch`, `-w`, `--follow` and `logs -f`. Use `wait-ready` for bounded polling of Deployment, StatefulSet and DaemonSet status. Report failure conditions, request errors or deadline expiry explicitly; do not infer success from a submitted change or treat missing status fields as success. For logs use bounded `--tail` reads rather than a persistent stream.

## Task References

| Task | Reference |
| --- | --- |
| Deployments | [task-deployment-management.md](references/task-deployment-management.md) |
| StatefulSets and DaemonSets | [task-statefulset-daemonset-management.md](references/task-statefulset-daemonset-management.md) |
| Jobs and CronJobs | [task-job-cronjob-management.md](references/task-job-cronjob-management.md) |
| HPA | [task-hpa-scaling.md](references/task-hpa-scaling.md) |
| Service and Ingress | [task-service-ingress.md](references/task-service-ingress.md) |
| ConfigMap, Secret and PVC | [task-config-secret-storage.md](references/task-config-secret-storage.md) |
| Pod status, logs and events | [task-pod-observability.md](references/task-pod-observability.md) |
| Namespaces | [task-namespace-management.md](references/task-namespace-management.md) |
| Permissions | [iam-policies.md](references/iam-policies.md) |
| Verification | [verification-method.md](references/verification-method.md) |

## Output

Report the cluster, namespace, target, operation and actual result. Distinguish accepted, in-progress, ready, failed and unknown states; include error details without secrets. For cleanup, verify that created resources have been removed and call out any unverified cloud resources.
