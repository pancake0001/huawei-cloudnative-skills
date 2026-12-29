---
name: huawei-cloud-cce-cluster-management
description: |
  Huawei Cloud CCE (Cloud Container Engine) cluster lifecycle management skill using hcloud CLI (KooCLI) for Huawei Cloud API calls and kubectl cce plugin for Kubernetes node operations (cordon/uncordon/drain/status).
  Use this skill when the user wants to: (1) create, delete, hibernate, or awake CCE clusters, (2) list clusters and query cluster/node/nodepool/addon information, (3) manage node pools and extension scaling groups (create, update, delete, resize), (4) manage nodes (create, delete, cordon, uncordon, drain), (5) manage addons (install, uninstall, update), (6) bind/unbind cluster EIP for public access, (7) get cluster kubeconfig.
  Trigger: user mentions "CCE cluster", "create cluster", "delete cluster", "node pool", "node management", "hibernate cluster", "awake cluster", "addon", "kubeconfig", or "EIP binding"
tags: [cce, kubernetes, cluster-management, nodepool, addon]
version: 2.0.0
---

# Huawei Cloud CCE Cluster Management

## Overview

The Python entry accepts `--domain_id <account-id>` (also `--domain-id` or `--domian_id`) and forwards it as `--cli-domain-id` to hcloud. The optional `--x_user_auth_token` is accepted and ignored; it is not used for authentication or sent to child processes.

Manage CCE (Cloud Container Engine) cluster lifecycle, including cluster creation/deletion/hibernation/awakening, node pool management, node scheduling control,
and addon management.

The skill executes Huawei Cloud API calls through **hcloud (KooCLI)** and Kubernetes node operations (cordon/uncordon/drain/status) through **kubectl cce** (the
kubectl-cce plugin). The plugin connects to the CCE API Gateway using AK/SK credentials — no cluster EIP or manual kubeconfig required. Two operations (create
cluster, create node pool) fall back to the Python SDK because of a known hcloud metadata parsing defect — see [cce-api-guide.md](references/cce-api-guide.md).

**kubectl cce dependency**: Use [huawei-cloud-kubectl-cce-installer](../huawei-cloud-kubectl-cce-installer/SKILL.md) for plugin availability, installation,
credential handling, and command usage. Follow its [plugin usage](references/kubectl-cce.md) contract.

## ⛔ Security Constraints

### Dangerous Operation Confirmation Mechanism

> **This skill strictly enforces a two-step confirmation mechanism for all dangerous operations to prevent accidental service disruption or data loss.**

Destructive and disruptive operations listed below require `confirm=true` where supported. Cluster, node-pool and direct-node creation, node-pool resizing and configuration changes, add-on install/update, and EIP bind/unbind instead require the one-use `confirmation_token` from their previews; `confirm=true` alone does not authorize those actions.

#### Operations Requiring Confirmation

| Tool                           | Operation Type | Risk Level  | Description                                                    |
| ------------------------------ | -------------- | ----------- | -------------------------------------------------------------- |
| `huawei_delete_cce_cluster`    | Delete         | 🔴 Critical | Deletes entire CCE cluster, irreversible                       |
| `huawei_hibernate_cce_cluster` | Hibernate      | 🟠 High     | Stops all workloads, pauses control plane billing              |
| `huawei_awake_cce_cluster`     | Awake          | 🟠 High     | Resumes cluster from hibernation                               |
| `huawei_resize_cce_nodepool`   | Scale          | 🟡 Medium   | Adjusts node pool size, affects capacity                       |
| `huawei_delete_cce_nodepool`   | Delete         | 🟠 High     | Deletes node pool, affects business capacity                   |
| `huawei_delete_cce_node`       | Delete         | 🟠 High     | Removes node from cluster, affects scheduling                  |
| `huawei_uninstall_cce_addon`   | Uninstall      | 🟠 High     | Removes addon, may affect cluster functionality                |
| `huawei_cce_node_cordon`       | Cordon         | 🟡 Medium   | Marks node unschedulable, new pods won't be assigned           |
| `huawei_cce_node_uncordon`     | Uncordon       | 🟡 Medium   | Marks node schedulable, new pods may be assigned immediately   |
| `huawei_cce_node_drain`        | Drain          | 🟠 High     | Cordons + evicts all pods from node, affects running workloads |

#### Workflow

**Step 1: Preview Operation** - Call without `confirm` parameter

```bash
# Example: Preview cluster deletion
python3 huawei-cloud.py huawei_delete_cce_cluster \
  region="<region>" \
  cluster_id=xxx
```

Returns: operation preview, risk warning, confirmation example

**Step 2: Confirm Execution** - Call with `confirm=true`

```bash
# Example: Confirm and execute deletion
python3 huawei-cloud.py huawei_delete_cce_cluster \
  region="<region>" \
  cluster_id=xxx \
  confirm=true
```

### Credential Security

✅ **This skill strictly follows these security rules:**

1. **No persistent credential storage** - Never saves AK/SK, tokens, or certificates to disk
2. **No long-term memory cache** - AK/SK exists only during API call, released afterward
3. **Only project ID memory cache** - Non-sensitive project ID cached in process memory
4. **No credential leakage** - Never includes AK/SK in logs, responses, or errors
5. **Temporary file cleanup** - Temporary kubeconfig files are deleted immediately after use
6. **Credential mode aware** - Explicit CLI credentials take priority over environment credentials. The resolved AK/SK and optional STS token are forwarded to hcloud as CLI flags; kubectl-cce receives explicit credentials as CLI flags, or resolved environment credentials through its sanitized child environment. CLI flags may be visible to other local processes. Never abort solely because the assistant cannot see runtime-injected credentials.

Credentials are resolved from parameters or environment variables (process-level, never written to disk):

- **Permanent credentials**: `HW_ACCESS_KEY` + `HW_SECRET_KEY`
- **Temporary credentials** (recommended for CI/CD / IAM temporary access keys): `HW_ACCESS_KEY` + `HW_SECRET_KEY` + `HW_SECURITY_TOKEN`
- `HW_PROJECT_ID` is optional; when it is not used, the skill attempts to resolve the project through `hcloud IAM KeystoneListProjects`. Every kubectl-cce call requires the resolved project ID.
- Per-call `ak` / `sk` parameters override the environment variables for that single call

> **Do not pre-check-and-abort on missing env vars.** In sandbox mode the LLM and the runtime are different environments; the LLM cannot see runtime-injected
> credentials, so an env-var pre-check would falsely abort. Only pre-flight non-sensitive items (plugin installed, `cluster-id`/`region` known). On auth
> failure, localize per [troubleshooting.md](references/troubleshooting.md) (dual-path: env-var vs runtime-injection).

**Security note:** hcloud receives the resolved credentials as CLI flags even when their source is the environment, so local process visibility can expose them. Use a trusted execution environment, avoid logging command lines, and prefer temporary credentials where appropriate.

```bash
# Permanent
export HW_ACCESS_KEY="your-access-key-id"
export HW_SECRET_KEY="your-secret-access-key"
export HW_REGION_NAME="<region>"

# Temporary (add security token)
export HW_SECURITY_TOKEN="your-security-token"
```

### Node Login Password Security

When creating nodes or node pools, the login credential is resolved with the following **three-level priority**:

1. **`ssh_key` parameter** — SSH key pair name (preferred when available). Mutually exclusive with password.
2. **`password` parameter** — raw node login password passed per call (8–26 chars, ≥3 of: uppercase / lowercase / digits / special).
3. **`CCE_NODE_PASSWORD` environment variable** — used when neither `ssh_key` nor `password` is provided.
4. **Auto-generated random password** — when none of the above is supplied, the skill generates a strong random password automatically.

> ⚠️ **The auto-generated password is NEVER returned in the tool response** (not in `data`, not in `message`, not in logs). To access the node afterwards, the
> user must **reset the node password** via the CCE console or the ECS API. The success message only contains a hint instructing the user to reset the password.

The raw password is never sent to the CCE API directly; the skill applies SHA-512 salted encryption + base64 encoding internally (see
[cce-cluster-parameters.md](references/cce-cluster-parameters.md)).

---

## Prerequisites

### CLI Tools

- **`hcloud`** (Huawei Cloud KooCLI 7.2+) — drives all Huawei Cloud API calls. Install:

  ```bash
  curl -sSL https://cn-north-4-hdn-koocli.obs.cn-north-4.myhuaweicloud.com/cli/latest/hcloud_install.sh -o ./hcloud_install.sh && bash ./hcloud_install.sh
  hcloud version   # verify install
  ```

  **`kubectl` + `kubectl-cce` plugin** — required for node scheduling operations (cordon/uncordon/drain/status). Install via the
  [huawei-cloud-kubectl-cce-installer](../huawei-cloud-kubectl-cce-installer/SKILL.md) skill:

  ```bash
  # Check if already installed
  bash ../huawei-cloud-kubectl-cce-installer/scripts/install_kubectl_cce.sh --check

  # Install (after confirming the plan)
  sudo bash ../huawei-cloud-kubectl-cce-installer/scripts/install_kubectl_cce.sh --execute --bin-dir /usr/local/bin
  ```

  The `kubectl cce` plugin connects through the CCE API Gateway using AK/SK credentials — no cluster EIP or manual kubeconfig needed.

### Python Environment

- Python 3.8+
- Install SDK packages (retained for create-cluster / create-nodepool fallback) and helpers:

  ```bash
  pip install huaweicloudsdkcce huaweicloudsdkcore huaweicloudsdkiam pyyaml
  ```

  Node password hashing uses system SHA-512 crypt or OpenSSL (`passwd -6`) without `passlib`. Alternatively, provide an SSH key. `huaweicloudsdkcce` + `huaweicloudsdkcore` + `huaweicloudsdkiam` are used by the two SDK fallback functions (create
  cluster, create node pool) and IAM project-ID resolution. `pyyaml` parses hcloud JSON output.

### Environment Variables

The skill resolves credentials from explicit input before environment variables. Use `--ak` / `--sk` and optional `--security_token`, or the equivalent `--cli-access-key` / `--cli-secret-key` / `--cli-security-token`; both `--flag value` and `--flag=value` work. Conflicting aliases or incomplete explicit credentials fail rather than filling missing values from the environment. `region` and `project_id` inputs take precedence over their respective environment fallbacks.

- hcloud receives the resolved credentials via CLI flags and an AK/SK authentication mode; inherited credential environment aliases are removed from its child environment.
- kubectl-cce receives explicit credentials via CLI flags; in environment mode it receives the resolved credentials in a cleaned child environment. Explicit credentials are not supplemented with a stale environment token.

> **🔒 Do not pre-check-and-abort.** The LLM-side environment may legitimately lack credentials in sandbox mode (they are injected at the execution entry). Only
> the execution-time resolver needs them; if no source has credentials, `dispatcher.py` returns a clear "Credentials not provided" error for dual-path
> localization.

```bash
# Env-var mode (ordinary environments): set at session level
export HW_ACCESS_KEY="your-access-key-id"
export HW_SECRET_KEY="your-secret-access-key"
export HW_REGION_NAME="<region>"
# Optional, for temporary credentials:
export HW_SECURITY_TOKEN="your-security-token"
# Optional, for node login when ssh_key is not used:
export CCE_NODE_PASSWORD="your-password"
```

(Injection mode needs no user env setup — the runtime injects at the entry.)

### IAM Permission Policies

Ensure the IAM user has the minimum required permissions:

| Permission            | Description                                |
| --------------------- | ------------------------------------------ |
| `cce:cluster:list`    | List clusters                              |
| `cce:cluster:get`     | Get cluster details                        |
| `cce:cluster:create`  | Create clusters                            |
| `cce:cluster:delete`  | Delete clusters                            |
| `cce:cluster:update`  | Update clusters (hibernate/awake/bind EIP) |
| `cce:node:list`       | List nodes                                 |
| `cce:node:get`        | Get node details                           |
| `cce:node:create`     | Create nodes                               |
| `cce:node:delete`     | Delete nodes                               |
| `cce:node:update`     | Update nodes (cordon/uncordon/drain)       |
| `cce:nodepool:list`   | List node pools                            |
| `cce:nodepool:create` | Create node pools                          |
| `cce:nodepool:delete` | Delete node pools                          |
| `cce:nodepool:update` | Update node pools (resize)                 |
| `cce:addon:list`      | List addons                                |
| `cce:addon:get`       | Get addon details                          |
| `cce:addon:create`    | Install addons                             |
| `cce:addon:update`    | Update addons                              |
| `cce:addon:delete`    | Uninstall addons                           |

---

## Parameter Confirmation

For the required and optional parameters of every public tool, defaults, JSON formats, and runnable examples, read [Tool Parameters](references/tool-parameters.md) before invoking a tool. In particular, create-nodepool uses `initial_node_count`, while resize-nodepool requires `node_count` as the desired total, not the number to add or remove.

Collect all required and conditionally required inputs together before executing a change; present missing choices in one request. For cluster creation collect `region`, `cluster_name`, `vpc_id`, `subnet_id`, and `flavor_id`. For node-pool creation collect `region`, `cluster_id`, `nodepool_name`, `flavor`, `availability_zone`, `root_volume_size`, and `root_volume_type`; additionally collect `min_node_count` and `max_node_count` when autoscaling is enabled. For resizing collect `region`, `cluster_id`, `nodepool_id`, and the requested desired total or increase/decrease. Use read-only preparation to resolve candidates and calculate the desired total; never guess a resource. Show the effective defaults, node count, network, disks, login method, charges and disruption before confirmation. If the user wants an empty pool, explicitly use `initial_node_count=0` rather than accepting its default of 1. A `needs_input` response lists all missing required parameters; do not repeatedly invoke the creation tool with guessed values.

### Guided Preparation

Use the read-only preparation tools before creating a cluster or node pool or resizing a node pool. They do not perform the operation. Ask the user for missing choices; never select a VPC, subnet, specification, zone, or node pool automatically. `ready=true` means only that the preflight has the inputs it checks; compatibility, quota, pricing, and operation success are not guaranteed.

| Tool | Required inputs | Purpose |
| --- | --- | --- |
| `huawei_prepare_cce_cluster` | `region` | Show missing inputs and VPC, subnet or cluster specification candidates; verify a supplied VPC and subnet relationship. |
| `huawei_prepare_cce_nodepool` | `region`, `cluster_id` | Read the cluster, suggest its host subnet, and show missing parameters and zone or ECS specification candidates. |
| `huawei_prepare_cce_nodepool_resize` | `region`, `cluster_id` | List node pools if no target is supplied; otherwise compute the desired total from `node_count`, `add_count`, or `remove_count`. |

For resizing, use `huawei_prepare_cce_nodepool_resize` to determine the desired total, then call `huawei_resize_cce_nodepool` with that `node_count` for its token-bound preview. Show the exact cluster, pool, current count, change, desired total, and possible cost or disruption; after explicit user confirmation repeat the identical resize inputs and credentials with `confirmation_token`. The tool rechecks the count and stops if it changed; the recheck and cloud call are not atomic. Cluster, node-pool, and direct-node creation follow the same token-bound preview and confirmation pattern. Never expose credentials or passwords in previews.

For node and node-pool creation, obtain the user's data-disk configuration (`data_volumes`) before preview. If the user explicitly chooses to try without a data disk after reviewing the risk, pass `allow_no_data_volumes=true`; this does not establish CCE compatibility. Never silently invent or omit the data disk.

For node-pool login, recommend an existing SSH key pair (`ssh_key`). A password supplied as a command argument may be visible in process listings or shell history. If neither `ssh_key` nor `password` is supplied, creation uses `CCE_NODE_PASSWORD` when set; otherwise it generates a random password that is not returned, so password login later requires a reset. Explain the effective choice before confirmation without displaying the password.

The creation preview distinguishes `parameters_complete` from individual `checks`: an API-listed flavor or observed subnet IP count is not a guarantee of category compatibility or capacity. Show unchecked price, Kubernetes-version and remaining quota details to the user. Display the effective Pod ENI subnet, including fallback to the node subnet when applicable; this tool does not request an EIP. It checks for an existing exact cluster name both before issuing and consuming a token, but this is not an atomic uniqueness lock. On timeout or an uncertain result, inspect the cluster and its job before retrying.

### Input Parameter Validation
Required parameters must be provided before execution. A required `cluster_id`, or an optional `cluster_id` supplied by the user, must pass the following validation before any cluster-targeted request. Query tools may query the region globally only when their optional `cluster_id` is omitted:
1. Check whether `cluster_id` is a standard UUID:
   - UUID: call `hcloud CCE ShowCluster` to verify it.
   - Otherwise: call `hcloud CCE ListClusters`, perform an exact and unique name match, convert it to a UUID, then call `ShowCluster` to verify it.
If a required `cluster_id` is missing, or any supplied `cluster_id` is invalid, unmatched, or ambiguous, stop the operation and require the user to provide the correct region and cluster ID. A supplied invalid `cluster_id` must never fall back to a global query; never guess or select a cluster. For any other required resource identifier, first use the corresponding read-only query tool to list candidates when the user cannot provide an unambiguous value, then ask the user to choose; never select a candidate automatically.

### Authentication Parameters

| Parameter         | Env Variable        | Required | Description                                        |
| ----------------- | ------------------- | -------- | -------------------------------------------------- |
| Access Key ID     | `HW_ACCESS_KEY`     | ✅       | Huawei Cloud AK, permanent or temporary credential |
| Secret Access Key | `HW_SECRET_KEY`     | ✅       | Huawei Cloud SK, permanent or temporary credential |
| Region            | `HW_REGION_NAME`    | ✅       | Region, e.g. `cn-north-4`                          |
| Security Token    | `HW_SECURITY_TOKEN` | ❌       | Temporary credential security token, STS only      |
| Node Password     | `CCE_NODE_PASSWORD` | ❌       | Node login password, auto-generated if not set     |

### Cluster Parameters

| Parameter                | Required | Default    | Description                                                           |
| ------------------------ | -------- | ---------- | --------------------------------------------------------------------- |
| `cluster_name`           | ✅       | —          | Cluster name, recommended `<env>-<app>-cluster`                       |
| `cluster_id`             | Operation-specific | N/A | Target CCE cluster UUID, or an exact cluster name resolved and verified through hcloud. Required for cluster-scoped query, control, node-pool, and node operations; not required when creating a cluster. |
| `cluster_type`           | ❌       | `Turbo`    | Cluster category (`Turbo` or `CCE`; `VirtualMachine` is a legacy alias for `CCE`) |
| `availability_zone`      | ❌       | API default | Control-plane availability zone, such as `cn-north-4a`               |
| `container_network_type` | ❌       | `eni`      | Container network type, `eni` for Turbo clusters                      |
| `cluster_version`        | ❌       | API latest | Kubernetes version, auto-select latest if omitted                     |
| `vpc_id`                 | ✅       | —          | VPC ID                                                                |
| `subnet_id`              | ✅       | —          | Subnet ID                                                             |
| `flavor_id`              | ✅ for confirmation | Not specified | Cluster specification, e.g. `cce.s1.small`; not the ECS node flavor |
| `confirm`                | Operation-specific | `false` | Used for certain delete/hibernate operations; node-pool resize uses `confirmation_token` instead |

Cluster `flavor_id` and node `flavor` are different parameters. Select a supported cluster specification before creation; the guarded entry point will not issue a confirmation token without it. Node and node-pool creation use `flavor` for the ECS instance specification, such as `c7.large.2`.

### Node Pool Parameters

| Parameter          | Required | Default | Description                                     |
| ------------------ | -------- | ------- | ----------------------------------------------- |
| `nodepool_name`    | ✅       | —       | Node pool name, recommended `<env>-<role>-pool` |
| `initial_node_count` | ❌     | `1`     | Initial node count when creating a node pool    |
| `node_count`       | Operation-specific | — | Desired total node count when resizing a node pool |
| `min_node_count`   | Required when autoscaling is enabled | — | Auto-scaling minimum; non-negative integer |
| `max_node_count`   | Required when autoscaling is enabled | — | Auto-scaling maximum; no less than the minimum |
| `ssh_key`          | ❌       | —       | SSH key pair name, takes priority over password |
| `flavor`           | ✅       | —       | ECS node specification, e.g. `c7.large.2`       |
| `availability_zone` | ✅      | —       | Node availability zone                          |
| `root_volume_size` | ✅       | —       | Root disk size (GB)                             |
| `root_volume_type` | ✅       | —       | Root disk type                                  |
| `data_volumes`     | ❌       | —       | JSON array of data disk `size` and `type` objects; may be required by CCE |

### Other Parameters

| Parameter  | Required | Default | Description                                        |
| ---------- | -------- | ------- | -------------------------------------------------- |
| `duration` | ❌       | `30`    | Kubeconfig validity period (days), pass as integer |
| `eip_id`   | Required for binding | — | Explicitly selected existing EIP ID; never auto-select or auto-create |
| `addon_id` | ❌       | —       | Addon ID (UID), required for detail query          |

## Core Commands

### Cluster Query

| Tool                        | Function                        | Parameters                         |
| --------------------------- | ------------------------------- | ---------------------------------- |
| `huawei_list_cce_clusters`  | List all CCE clusters in region | `region`                           |
| `huawei_get_cce_nodes`      | Get detailed node information   | `region`, `cluster_id`             |
| `huawei_get_cce_kubeconfig` | Get cluster kubeconfig          | `region`, `cluster_id`, `duration` |

### Cluster Management

| Tool                            | Function                                         | Risk Level  | Requires Confirmation |
| ------------------------------- | ------------------------------------------------ | ----------- | --------------------- |
| `huawei_create_cce_cluster`     | Create CCE cluster                               | 🟠 R1       | **Yes, one-use token** |
| `huawei_get_cce_cluster_status` | Read or wait for cluster status                  | 🟢 R3       | No                    |
| `huawei_delete_cce_cluster`     | Delete CCE cluster                               | 🔴 Critical | **Yes**               |
| `huawei_hibernate_cce_cluster`  | Hibernate cluster                                | 🟠 High     | **Yes**               |
| `huawei_awake_cce_cluster`      | Awake cluster                                    | 🟠 High     | No                    |
| `huawei_bind_cce_cluster_eip`   | Bind the explicitly selected existing EIP        | 🟠 R1       | **Yes, one-use token** |
| `huawei_unbind_cce_cluster_eip` | Unbind cluster EIP                               | 🟠 R1       | **Yes, one-use token** |

> Binding requires an explicitly selected existing `eip_id`; it never selects or creates an EIP. Binding and unbinding return a preview first. After explicit user confirmation, repeat the same inputs and credentials with the one-use `confirmation_token`; verify the resulting endpoint. Public access and EIP charges must be reviewed before confirmation.

**Recommended defaults:**

- Cluster type: `Turbo` (best performance with ENI network)
- Container network: `eni` for Turbo clusters (default in this skill)
- Cluster version: **omit `cluster_version` to let the API pick the latest supported version**; specify it only when the user requires a specific Kubernetes
  version
- Naming format: `<env>-<app>-cluster` (e.g., `prod-web-cluster`)

### Node Pool Management

| Tool | Required parameters | Risk Level | Requires Confirmation |
| --- | --- | --- | --- |
| `huawei_list_cce_nodepools` | `region`, `cluster_id` | 🟢 Low | No |
| `huawei_create_cce_nodepool` | `region`, `cluster_id`, `nodepool_name`, `flavor`, `availability_zone`, `root_volume_size`, `root_volume_type` | 🟠 R1 | **Yes, one-use token** |
| `huawei_add_cce_nodepool_scale_group` | `region`, `cluster_id`, `nodepool_id`, `scale_group_name`, `flavor` | 🟠 R1 | **Yes, one-use token** |
| `huawei_update_cce_nodepool` | `region`, `cluster_id`, `nodepool_id`, at least one update field | 🟠 R1 | **Yes, one-use token** |
| `huawei_update_cce_nodepool_scale_group` | `region`, `cluster_id`, `nodepool_id`, `scale_group_id`, at least one update field | 🟠 R1 | **Yes, one-use token** |
| `huawei_delete_cce_nodepool_scale_group` | `region`, `cluster_id`, `nodepool_id`, `scale_group_id` | 🔴 R0 | **Yes, one-use token** |
| `huawei_delete_cce_nodepool` | `region`, `cluster_id`, `nodepool_id` | 🟠 High | **Yes** |
| `huawei_resize_cce_nodepool` | `region`, `cluster_id`, `nodepool_id`, `node_count` (desired total) | 🟠 R1 | **Yes, one-use token** |

**Recommended defaults:**

- Naming format: `<env>-<role>-pool` (e.g., `prod-worker-pool`)
- Initial node count: 2 for HA, or 0 with autoscaling
- Enable autoscaling for dynamic scaling
- For Turbo clusters, use ENI-compatible flavors (e.g., `c7.large.2`)

### Node Management

| Tool                       | Function                          | Risk Level | Requires Confirmation |
| -------------------------- | --------------------------------- | ---------- | --------------------- |
| `huawei_list_cce_nodes`    | List cluster nodes                | 🟢 Low     | No                    |
| `huawei_create_cce_node`   | Create nodes directly             | 🟠 R1      | **Yes, one-use token** |
| `huawei_delete_cce_node`   | Delete node                       | 🟠 High    | **Yes**               |
| `huawei_cce_node_cordon`   | Mark node unschedulable           | 🟡 Medium  | **Yes**               |
| `huawei_cce_node_uncordon` | Mark node schedulable             | 🟡 Medium  | **Yes**               |
| `huawei_cce_node_drain`    | Cordon + evict all pods from node | 🟠 High    | **Yes**               |
| `huawei_cce_node_status`   | Query node scheduling status      | 🟢 Low     | No                    |

Node scheduling operations (`cordon`, `uncordon`, `drain`, `status`) are executed via **kubectl cce** — the kubectl-cce plugin connects to the CCE API Gateway
using AK/SK credentials. **No cluster EIP or manual kubeconfig required**. The plugin handles cordon, eviction, PodDisruptionBudget (PDB) compliance, and
DaemonSet pod skipping natively.

`huawei_cce_node_drain` follows **standard drain semantics**: it first cordons the node, then evicts eligible resident pods via the Kubernetes Eviction API, which respects PodDisruptionBudgets (PDBs); DaemonSet pods are normally ignored. Preview lists namespaces and queries each namespace with a server-side node field selector, without `-A`. Namespace-list and pod-list permissions across the cluster are required. If any query is incomplete or fails, the namespace list changes, more than 200 namespaces exist, or inspection exceeds 120 seconds, drain is blocked; never interpret an incomplete preview as no affected pods. The check is repeated before execution, but the displayed list is a point-in-time snapshot, not a lock, and can include DaemonSet pods. After any timeout or error, inspect the node scheduling state and pod placement before retrying: cordon or eviction may already have taken effect.

> **Note:** Prefer node pools for managed scaling. Direct node creation is for special cases.

### Addon Management

| Tool                          | Function            | Risk Level | Requires Confirmation |
| ----------------------------- | ------------------- | ---------- | --------------------- |
| `huawei_list_cce_addons`      | List cluster addons | 🟢 Low     | No                    |
| `huawei_get_cce_addon_detail` | Get addon details   | 🟢 Low     | No                    |
| `huawei_install_cce_addon`    | Install addon       | 🟠 R1      | **Yes, one-use token** |
| `huawei_uninstall_cce_addon`  | Uninstall addon     | 🟠 High    | **Yes**               |
| `huawei_update_cce_addon`     | Update addon        | 🟠 R1      | **Yes, one-use token** |

**Common addons:**

- `coredns` - DNS service
- `metrics-server` - Monitoring metrics
- `everest` - Storage driver

> **Addon notes (from E2E verification):**
>
> - `huawei_get_cce_addon_detail` and `huawei_uninstall_cce_addon` require the addon **UID** (from `huawei_list_cce_addons` → `metadata.uid`), not the addon
>   name.
> - Addon status is in the `status.status` field (e.g., `running`, `upgrading`, `abnormal`), not `spec.status`.
> - Updating an addon requires `addon_version`. Supplied versions are checked against regional templates; cluster compatibility and required configuration values still need review.
> - Set `wait_seconds` to wait for a final status; `accepted`, `timeout`, or `unknown` does not confirm the addon is running. See [tool parameters](references/tool-parameters.md).
> - After `huawei_update_cce_addon`, the addon may enter `upgrading` state. Wait for it to return to `running` before performing subsequent operations (e.g.,
>   uninstall).

### Network Prerequisites

| Tool                      | Function                               | Parameters                   |
| ------------------------- | -------------------------------------- | ---------------------------- |
| `huawei_list_vpc`         | List VPCs with CIDR info               | `region`                     |
| `huawei_list_vpc_subnets` | List subnets with AZ info              | `region`, `vpc_id`(optional) |
| `huawei_list_eips`        | List EIPs (shows bound/unbound status) | `region`                     |
| `huawei_delete_eip`       | Delete an EIP (frees public IP)        | `region`, `publicip_id`      |

**Use these tools to find VPC/subnet IDs before cluster creation.**

---

## Supported Regions

| Region Code    | Region Name                    |
| -------------- | ------------------------------ |
| cn-north-4     | North China-Beijing 4          |
| cn-north-1     | North China-Beijing 1          |
| cn-north-2     | North China-Beijing 2          |
| cn-east-3      | East China-Shanghai 1          |
| cn-south-1     | South China-Guangzhou          |
| cn-south-2     | South China-Guangzhou Friendly |
| cn-east-4      | East China II                  |
| cn-southwest-2 | Guiyang 1                      |
| ap-southeast-1 | Asia-Pacific-Hong Kong         |
| ap-southeast-2 | Asia-Pacific-Bangkok           |
| ap-southeast-3 | Asia-Pacific-Singapore         |

---

## Output Format

All tools return JSON-formatted results containing:

- `status`: operation result (`success` / `error`)
- `data`: operation-specific response (cluster info, node list, addon details, etc.)
- `message`: human-readable description of the result
- `warning`: risk warning for dangerous operations (preview mode only)

## Verification

See [verification-method.md](references/verification-method.md) for detailed verification steps. Quick checklist:

1. `hcloud version` (should be 7.2+)
2. `kubectl version --client`
3. Verify `HW_ACCESS_KEY` / `HW_SECRET_KEY` env vars are set (add `HW_SECURITY_TOKEN` for temporary credentials)
4. `hcloud CCE ListClusters --cli-region="<region>"` (connectivity test)
5. Test dangerous operation preview (call without `confirm=true`)

## Best Practices

- Use environment variables (`HW_ACCESS_KEY` / `HW_SECRET_KEY`) for credentials — avoid hardcoding; add `HW_SECURITY_TOKEN` for temporary credentials
- Always preview dangerous operations and use the operation's documented confirmation mechanism
- Prefer Turbo clusters (`container_network_type=eni`) — the default — for high-performance workloads
- Omit `cluster_version` unless the user requires a specific Kubernetes version
- Resize node pools during low-traffic periods to minimize business impact
- Keep node pools at ≥2 nodes for production workloads to ensure redundancy
- Regularly check cluster health via `huawei_list_cce_clusters`

---

## References

| Document                                                              | Description                          |
| --------------------------------------------------------------------- | ------------------------------------ |
| [task-cluster-management.md](references/task-cluster-management.md)   | Cluster lifecycle operations         |
| [task-nodepool-management.md](references/task-nodepool-management.md) | Node pool operations                 |
| [task-node-management.md](references/task-node-management.md)         | Node scheduling operations           |
| [iam-policies.md](references/iam-policies.md)                         | IAM permission policies              |
| [verification-method.md](references/verification-method.md)           | Verification steps                   |
| [troubleshooting.md](references/troubleshooting.md)                   | Troubleshooting guide                |
| [cce-api-guide.md](references/cce-api-guide.md)                       | hcloud operation reference           |
| [cce-cluster-parameters.md](references/cce-cluster-parameters.md)     | Cluster/nodepool creation parameters |

---

## Notes

- Ensure AK/SK (and `HW_SECURITY_TOKEN` for temporary credentials) has correct IAM permissions
- Different regions may have different resource availability
- All dangerous operations require confirmation
- Deletion operations are irreversible
- Hibernate cluster stops all workloads - use during non-business hours
- Node drain uses `kubectl drain` natively: handles cordon + eviction + PDB compliance + DaemonSet skip automatically. Use
  `--ignore-daemonsets --delete-emptydir-data` flags.
- Turbo clusters recommended for best performance with ENI network
- Create cluster / create node pool use the Python SDK fallback due to a known hcloud metadata parsing defect; all other operations use hcloud CLI


## x509 TLS Retry

If a `kubectl cce` command returns an `x509` certificate-validation error, repeat the same command with `--cce-insecure-upstream-tls=true` immediately after `cce`. For example: `kubectl cce --cce-insecure-upstream-tls=true --cluster-id <cluster-id> --project-id <project-id> ...`. Use this option only when that TLS validation error occurs.


## Cluster ID Input

`cluster_id` must use a standard UUID. A UUID is verified with `CCE ShowCluster` before the requested operation. If the input is not a standard UUID, first list CCE clusters and perform an exact cluster-name match; convert the name to its UUID only when there is one match. If there is no match or more than one match, require the user to provide a UUID. Never guess or arbitrarily select a cluster.
