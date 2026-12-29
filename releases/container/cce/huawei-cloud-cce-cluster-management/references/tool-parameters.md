# Tool Parameters

This reference describes the actual `scripts/huawei-cloud.py` dispatcher. Use `python3 scripts/huawei-cloud.py <tool> key=value ...` from the skill directory. Ordinary parameters use `key=value`, not `--key value`; the three credential flags are the exception. Quote JSON values as one shell argument. Do not put credential or password values in logs, reports, or shell history.

## Common Parameters

- `region`: pass the region from the user or conversation as `region="<region>"`. If the parameter is absent, the dispatcher tries `HW_REGION_NAME`; an explicitly empty region is invalid and does not fall back.
- `cluster_id`: required by cluster-scoped actions. Supply a verified UUID or an exact, unique cluster name; the dispatcher resolves and validates a supplied value before the action. Never broaden a failed scoped query.
- `project_id`: optional; explicit input takes priority. Without explicit credentials, supported project environment variables are tried next; otherwise credential resolution attempts discovery. Pass the target project's ID explicitly when known.
- Credentials: prefer explicit `--ak "<access-key>" --sk "<secret-key>"` and, for temporary credentials, `--security_token "<security-token>"`. These are aliases of `--cli-access-key`, `--cli-secret-key`, and `--cli-security-token`; flags also accept `--flag=value`. If omitted, supported environment credentials are used. Explicit credentials must be complete; conflicting aliases fail. Avoid exposing credentials in process listings.
- `confirm=true`: required for the destructive or disruptive actions indicated below where supported. Cluster, node-pool and node creation, node-pool resizing and configuration changes, add-on install/update, and EIP bind/unbind use a one-use `confirmation_token` instead. Review the exact target and impact before execution.
- A successful create, scale, delete, or lifecycle response may only mean the request was accepted. Query the resulting resource and wait for its actual state.

## Cluster Tools

| Tool | Required beyond `region` | Optional and behavior |
| --- | --- | --- |
| `huawei_prepare_cce_cluster` | None | Read-only preview. Lists candidates, checks existing names and VPC/subnet relationships, reports cluster quota and observed subnet IP counts when available, and marks unchecked items. Listed flavor and IP observations do not guarantee category compatibility, capacity or price. |
| `huawei_list_cce_clusters` | None | CCE list query filters may be passed as supported by the underlying hcloud API. |
| `huawei_create_cce_cluster` | `cluster_name`, `vpc_id`, `subnet_id`, `flavor_id` for confirmation | First call without `confirmation_token` to get a preview and one-use token. After user confirmation, repeat the same parameters and credentials with `confirmation_token=<token>`. Tokens expire after 300 seconds; changed inputs require a new preview. `cluster_type` defaults to `Turbo`; `container_network_type` defaults to `eni`; `eni_subnet_id` defaults to `subnet_id`; optional `cluster_version`, `availability_zone`, network CIDRs and `description`. `wait_seconds` defaults to `0`, with a maximum of `900`; `poll_interval_seconds` defaults to `15`. |
| `huawei_get_cce_cluster_status` | `cluster_id` | `wait_seconds=0` performs one read; `1..900` polls until ready, failed, or the deadline. `poll_interval_seconds` is `1..60` (default `15`). |
| `huawei_delete_cce_cluster` | `cluster_id`, `confirm=true` | Deletion is irreversible. Optional `ondemand_node_policy` (`delete`, `reset`, `retain`), `periodic_node_policy` (`reset`, `retain`), and `delete_evs`, `delete_eni`, `delete_net`, `delete_obs`, `delete_sfs`, `delete_sfs30`, `delete_efs` (`true`, `false`, `try`, `block`, `skip`, subject to API support). Explicitly review affected nodes and resources and cloud API defaults; never assume deleting a cluster will delete or retain every related resource. Use `hcloud CCE DeleteCluster --help` for current semantics. |
| `huawei_hibernate_cce_cluster` | `cluster_id`, `confirm=true` | Check cloud API completion and node state separately. |
| `huawei_awake_cce_cluster` | `cluster_id` | Check the cluster's resulting state; do not assume nodes are started. |
| `huawei_get_cce_kubeconfig` | `cluster_id` | `duration` is certificate validity in days, default `30`; handle returned credentials as sensitive. |
| `huawei_bind_cce_cluster_eip` | `cluster_id`, `eip_id` | Select an existing EIP explicitly; no automatic selection or creation. Preview and confirm with `confirmation_token`; association state must be available and unbound. Check costs and public exposure. |
| `huawei_unbind_cce_cluster_eip` | `cluster_id` | Preview the external endpoint and confirm with `confirmation_token`. No `eip_id` is required; the operation may interrupt public API access. |

Cluster `flavor_id` is not an ECS instance flavor. Node and node-pool creation use `flavor`, such as `c7.xlarge.2`, separately.

### Create Cluster Input Checklist

Gather the following inputs in one pass. A required value must be known before requesting the token-bound creation preview; query candidates and ask the user to choose when necessary. Show optional defaults and their consequences before confirmation.

| Parameter | Requirement | Source, default, or constraint |
| --- | --- | --- |
| `region` | **Required** | User or conversation; use `HW_REGION_NAME` only when no input was supplied. |
| `cluster_name` | **Required** | User-provided name; preflight checks for an existing exact name. |
| `vpc_id` | **Required** | Chosen VPC ID; `huawei_list_vpc` or `huawei_prepare_cce_cluster` can list candidates. |
| `subnet_id` | **Required** | Chosen node subnet ID in the VPC; list with `huawei_list_vpc_subnets` or preflight. |
| `flavor_id` | **Required for preview and creation** | CCE control-plane specification, not ECS `flavor`; preflight lists region candidates. Listing does not prove category compatibility or stock. |
| `cluster_type` | Optional | `Turbo` by default; `CCE` is also supported. Confirm the effective category. |
| `container_network_type` | Optional | `eni` by default. Confirm compatibility with the chosen cluster category. |
| `eni_subnet_id` | Optional | For ENI networking, falls back to `subnet_id`; show the effective Pod subnet and obtain agreement. |
| `cluster_version` | Optional | Omit to use the API-selected version; specify the user-requested version explicitly. |
| `availability_zone` | Optional | Omission leaves the selection to the API. Specify only when the user chooses a control-plane AZ. |
| `container_network_cidr`, `service_network_cidr`, `description` | Optional | Supply when requested; validate network choices against the deployment environment. |
| `project_id` | Optional | Explicit project ID takes priority; otherwise the tool attempts resolution. |
| `confirmation_token` | **Required to execute** | Obtain from the exact creation preview, then repeat the same inputs and credentials after user confirmation; expires after 300 seconds. |
| `wait_seconds`, `poll_interval_seconds` | Optional | Defaults `0` and `15`; use the same values in preview and execution. |

The tool does not request an EIP. A successful response can mean the request was accepted, not that cluster creation has finished. Check the cluster status; on an uncertain result inspect the existing cluster and job before retrying.

## Node Pool Tools

| Tool | Required beyond `region`, `cluster_id` | Optional and behavior |
| --- | --- | --- |
| `huawei_prepare_cce_nodepool` | None | Read-only preview. Accepts node-pool creation parameters and suggests the cluster host subnet when omitted. Lists availability zones and up to the first 50 ECS flavors when missing; lists may be incomplete and do not establish compatibility or stock. Shows missing choices and never returns a password. It does not verify storage compatibility or quota. |
| `huawei_prepare_cce_nodepool_resize` | None | Read-only preview. With no `nodepool_id`, lists candidate pools. Otherwise supply exactly one of `node_count` (desired total), `add_count`, or `remove_count`; the latter two must be positive. It rejects ambiguous names, unknown counts and unstable pools. Recheck after user confirmation and before execution. |
| `huawei_list_cce_nodepools` | None | Inspect returned node-pool IDs, names, current and desired sizes before a change. |
| `huawei_create_cce_nodepool` | `nodepool_name`, `flavor`, `availability_zone`, `root_volume_size`, `root_volume_type`; a data-disk decision | First call returns a preview and one-use token; after user confirmation repeat exactly the same inputs and credentials with `confirmation_token`. `initial_node_count` defaults to `1`; use `0` for an empty pool. Supply `data_volumes` or explicitly opt out as described below. Optional `os_type`, `subnet_id`, `ssh_key`, `password`, `autoscaling_enabled`; `min_node_count` and `max_node_count` are required when autoscaling is enabled. Do not substitute `node_count` for `initial_node_count`. |
| `huawei_add_cce_nodepool_scale_group` | `nodepool_id`, `scale_group_name`, `flavor` | Adds one extension scale group. `availability_zone` is optional; otherwise CCE inherits the default group's zone. Optional `autoscaling_enabled`, `min_node_count`, `max_node_count`, `autoscaling_priority`. Enabling autoscaling may create or remove nodes and incur charges. |
| `huawei_update_cce_nodepool` | `nodepool_id`, at least one update field | Updates the pool name, autoscaling, Kubernetes labels or taints. See the checklist below. |
| `huawei_update_cce_nodepool_scale_group` | `nodepool_id`, `scale_group_id`, at least one autoscaling update field | Updates an existing extension group's autoscaling settings. The default group cannot be updated here. |
| `huawei_delete_cce_nodepool_scale_group` | `nodepool_id`, `scale_group_id` | Removes one identified extension group from the complete group configuration; R0, explicit confirmation required. The default group cannot be deleted here. |
| `huawei_resize_cce_nodepool` | `nodepool_id`, `node_count`, `confirmation_token` for execution | `nodepool_id` must resolve uniquely by exact name or UUID. `node_count` is the desired **total** size, not a delta. First request a token-bound preview, then repeat identical inputs after confirmation. The tool rechecks the current count; this recheck and the cloud scale request are not atomic. |
| `huawei_delete_cce_nodepool` | `nodepool_id`, `confirm=true` | `nodepool_id` may be an exact name or UUID; verify the consequences for nodes and workloads. |

All four configuration operations preview first and require an explicit user confirmation followed by the identical request with `confirmation_token`. The token is single-use and expires after 300 seconds. They set `ignoreInitialNodeCount=true`, but enabling autoscaling can still cause scaling. Existing group configurations must contain their UID or group updates stop. The pre-confirmation comparison is not atomic with the cloud update. Check flavor and AZ compatibility, availability, cost, and existing node impacts. If the request times out or the outcome is uncertain, inspect the node pool before retrying.

### Update Node Pool And Extension Groups

Common required inputs are `region`, `cluster_id` and `nodepool_id`; use a UUID or exact unique name. Include at least one update field:

| Operation | Field | Requirement and behavior |
| --- | --- | --- |
| Pool update | `new_name` | Optional; 1-50 lowercase letters, digits and hyphens, starting with a letter and ending with a letter or digit. |
| Pool or extension group update | `autoscaling_enabled`, `min_node_count`, `max_node_count`, `autoscaling_priority` | Optional; booleans are `true`/`false`; counts and priority are non-negative integers. When enabling, known minimum and maximum are required and minimum must not exceed maximum. Extension groups require minimum at least 1. Changing autoscaling may create or remove nodes. |
| Pool update | `scale_down_cooldown` | Optional non-negative integer, in minutes. |
| Pool update | `labels` and `label_sync_policy` | Both required together. `labels` is the **complete replacement** JSON object; `{}` clears labels. Policy `refresh` synchronizes existing nodes; `ignore` does not. |
| Pool update | `taints` and `taint_sync_policy` | Both required together. `taints` is the **complete replacement** JSON array; `[]` clears taints. Each entry has `key`, optional `value`, and `effect` (`NoSchedule`, `PreferNoSchedule`, or `NoExecute`). Policy is `refresh` or `ignore`. |
| Extension group update/delete | `scale_group_id` | Required extension group UID or exact unique name. `default` is not supported. |
| Extension group update | `flavor`, `availability_zone` | Changing an existing group's flavor or AZ is blocked: CCE in Beijing 4 rejected both during testing. To use another flavor or AZ, consider adding a new extension group after reviewing impact and cost. |

Review before/after values and the effect of synchronization on existing nodes before confirming. Pass the returned `confirmation_token` using exactly the same inputs and credentials; changes detected in the pool configuration require a new preview.

```bash
# Preview pool autoscaling configuration; repeat identical inputs with confirmation_token after approval.
python3 scripts/huawei-cloud.py huawei_update_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" \
  autoscaling_enabled=true min_node_count=1 max_node_count=5

# Preview a complete label replacement; empty {} would clear custom labels.
python3 scripts/huawei-cloud.py huawei_update_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" \
  'labels={"team":"platform"}' label_sync_policy=ignore

# Preview an extension group's autoscaling priority change.
python3 scripts/huawei-cloud.py huawei_update_cce_nodepool_scale_group \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" \
  scale_group_id="<group-id>" autoscaling_priority=2
```

### Create Node Pool Input Checklist

Call `huawei_prepare_cce_nodepool` with the choices already known and collect all entries in `missing_parameters` together. Preflight suggests the host subnet but does not prove stock, disk compatibility, full quota, or price. Confirm the complete plan, including any generated login password and node count, before calling the creation tool.

| Parameter | Requirement | Source, default, or constraint |
| --- | --- | --- |
| `region`, `cluster_id` | **Required** | Region and existing cluster UUID or exact unique cluster name. |
| `nodepool_name` | **Required** | User-provided node-pool name. |
| `flavor` | **Required** | ECS node flavor, not cluster `flavor_id`; select a compatible flavor for the cluster, zone, and OS. Candidate lists can be incomplete. |
| `availability_zone` | **Required** | Chosen node AZ; preflight can list candidates. |
| `root_volume_size`, `root_volume_type` | **Required** | Positive system disk size in GiB and supported type, such as `SSD`; verify compatibility. |
| `initial_node_count` | Optional | Non-negative integer, default **1**. Set **0** explicitly for an empty pool; do not use `node_count` here. |
| `data_volumes` | Required unless explicitly opting out | Non-empty JSON array of objects with `size` (GiB) and `type`, e.g. `'data_volumes=[{"size":100,"type":"SSD"}]'`. Ask the user to choose disk size and type; do not infer compatibility or select them automatically. |
| `allow_no_data_volumes` | Optional | Set `true` only after the user explicitly chooses to try without a data disk and reviews the risk. Omission or `false` makes missing or empty `data_volumes` stop the preview. This flag does not prove the configuration is supported; CCE may reject it. |
| `subnet_id` | Optional | Omission uses the cluster host subnet; preflight displays its suggestion. Confirm the effective subnet. |
| `os_type` | Optional | Defaults to `Huawei Cloud EulerOS 2.0`; verify support for the selected flavor. |
| `autoscaling_enabled` | Optional | `false` by default; explicitly specify the desired policy. |
| `min_node_count`, `max_node_count` | **Required by preflight when autoscaling is enabled** | Non-negative integers, minimum no greater than maximum. Do not rely on the creation handler's zero defaults. |
| `ssh_key` or `password` | Optional | Prefer an existing SSH key pair. A password on the command line may be exposed in process listings or shell history. If neither is supplied, the tool uses `CCE_NODE_PASSWORD` when set; otherwise it generates a random password that is not returned and must be reset for later password login. Do not display passwords. |
| `project_id` | Optional | Provide the target project when known; otherwise the tool attempts resolution. |

### Resize Node Pool Input Checklist

| Parameter | Requirement | Source or constraint |
| --- | --- | --- |
| `region`, `cluster_id`, `nodepool_id` | **Required** | Identify the existing cluster and exact node-pool UUID or unique name. |
| `node_count`, `add_count`, or `remove_count` | **Exactly one for preparation** | `node_count` is the desired total; `add_count` and `remove_count` are positive changes. Preparation returns the desired total and current count. |
| `node_count` | **Required to execute** | Use the desired total returned by preparation, not the requested delta. |
| `expected_node_count` | Recommended | Pass the current count from a fresh preview so the tool detects a changed count before scaling; this is not an atomic lock. |
| `confirmation_token` | **Required to execute** | Obtain from the resize preview; after explicit user confirmation repeat identical inputs and credentials with the token. |

If the target pool is unstable, the current count is unavailable, or a recheck changes the plan, stop and refresh the preview rather than retrying blindly.

## Node Tools

| Tool | Required beyond `region`, `cluster_id` | Optional and behavior |
| --- | --- | --- |
| `huawei_list_cce_nodes`, `huawei_get_cce_nodes` | None | Both call CCE `ListNodes`. |
| `huawei_create_cce_node` | `flavor`, `availability_zone`, `root_volume_size`, `root_volume_type`, a data-disk decision; `confirmation_token` for execution | First call previews; after user confirmation repeat identical inputs and credentials with the one-use token. `node_count` is positive, default `1`; supply `data_volumes` or explicitly opt out as described below. Optional `os_type`, `subnet_id`, `ssh_key`, `password`. |
| `huawei_delete_cce_node` | `node_id`, `confirm=true` | Supply the CCE node ID; verify cloud instance and disk cleanup separately. |
| `huawei_cce_node_cordon`, `huawei_cce_node_uncordon`, `huawei_cce_node_drain` | `node_name`, `confirm=true` | Supply the exact Kubernetes node name; drain may be blocked by PodDisruptionBudgets. |
| `huawei_cce_node_status` | `node_name` | Read-only; uses the exact Kubernetes node name. |

`huawei_cce_node_drain` previews pods on the target node by listing namespaces and querying pods separately in each namespace, using a node field selector. It does not use `-A`. Namespace and pod listing permissions are required; failed or incomplete queries, a changed namespace list, more than 200 namespaces, or the 120-second inspection deadline block the operation. The preview includes DaemonSet pods, although drain normally skips them, and is a point-in-time snapshot rather than a lock. Execution repeats the inspection before invoking drain. Kubectl's drain timeout is 120 seconds and the outer process timeout is 150 seconds. If it times out or fails, inspect node scheduling and pod state before retrying because partial changes may have occurred.

For direct node creation, the same `data_volumes` / `allow_no_data_volumes` decision described in the node-pool checklist applies. An empty array does not count as a data disk. Neither option validates disk compatibility or determines the system-component storage mode.

`data_volumes` is a JSON array, for example `'data_volumes=[{"size":100,"type":"SSD"}]'`; `size` is in GiB and `type` is the volume type sent to CCE. Verify whether data volumes and the requested volume type are supported for the chosen node flavor. Login priority is `ssh_key`, then `password`, then `CCE_NODE_PASSWORD`, then an automatically generated password. The generated password is not returned; resetting it is required for later password login.

## Addon And Network Tools

| Tool | Required beyond `region` | Optional and behavior |
| --- | --- | --- |
| `huawei_list_cce_addons` | `cluster_id` | List installed addon instances. |
| `huawei_get_cce_addon_detail` | `cluster_id`, `addon_id` | `addon_id` is the addon instance ID. |
| `huawei_install_cce_addon` | `cluster_id`, `addon_template_name` | Optional `addon_version` and `values` as a JSON object. When a version is supplied, it is checked against regional templates. Preview, obtain user approval, then repeat identical inputs with `confirmation_token`. Cluster compatibility and required values are not automatically verified; check the template first. |
| `huawei_update_cce_addon` | `cluster_id`, `addon_id`, `addon_template_name`, `addon_version` | Optional `values` as a JSON object. The addon ID must match a current instance, and the version must exist in the regional template. Preview, obtain user approval, then repeat identical inputs with `confirmation_token`; review configuration and cluster compatibility first. |

Both operations accept optional `wait_seconds` (default `0`, maximum `600`) and `poll_interval_seconds` (default `10`, range `1`–`60`). Supply the same values for preview and confirmation. With a positive wait, the tool reports `running`, `failed`, `timeout`, or `unknown`; a timeout or unknown status does not mean the request failed, so inspect the add-on before retrying. Without a wait, `accepted` only means the operation was submitted.
| `huawei_uninstall_cce_addon` | `cluster_id`, `addon_id`, `confirm=true` | Confirm impact and check completion. |
| `huawei_list_vpc` | None | VPC filters supported by the underlying hcloud API may be passed. |
| `huawei_list_vpc_subnets` | None | `vpc_id` can narrow the results. |
| `huawei_list_eips` | None | Lists EIPs; does not bind one. |
| `huawei_delete_eip` | `publicip_id`, `confirm=true` | Destructive: only delete the identified EIP after explicit confirmation. |

For add-on installation and update, inspect current instances with `huawei_list_cce_addons` and the target template with `hcloud CCE ListAddonTemplates --addon_template_name=<name> --cli-region=<region> --cli-output=json`. Obtain the template's version-specific required values and compatibility information before previewing. `values` must be a single JSON object argument. The preview intentionally omits its contents because they may contain secrets; review the original values securely with the user. A request accepted by CCE is not proof that the add-on is running.

For EIP binding, use `huawei_list_eips` to present candidates and require the user to select an existing unbound EIP. Binding never selects or creates one. The following commands only preview; after explicit approval repeat the same command and credentials with `confirmation_token=<preview-token>`:

```bash
python3 scripts/huawei-cloud.py huawei_bind_cce_cluster_eip \
  region="<region>" cluster_id="<cluster-id>" eip_id="<existing-eip-id>"

python3 scripts/huawei-cloud.py huawei_install_cce_addon \
  region="<region>" cluster_id="<cluster-id>" addon_template_name="<template-name>" \
  addon_version="<version>" 'values={"example":"value"}'
```

## Examples

Replace quoted placeholders with validated input before running these examples; they are not shell environment variables. These examples do not select resources automatically. `project_id` can be omitted when automatic resolution is appropriate.

```bash
# Read-only discovery: ask the user to choose from the returned VPCs and subnets.
python3 scripts/huawei-cloud.py huawei_prepare_cce_cluster region="<region>"

# Preview a Turbo cluster. Review the returned plan and obtain user confirmation.
python3 scripts/huawei-cloud.py huawei_create_cce_cluster \
  region="<region>" cluster_name="<cluster-name>" cluster_type=Turbo \
  flavor_id="<cluster-flavor>" vpc_id="<vpc-id>" subnet_id="<node-subnet-id>" \
  eni_subnet_id="<pod-subnet-id>" project_id="<project-id>"

# After explicit confirmation, repeat the exact request with its one-use token.
python3 scripts/huawei-cloud.py huawei_create_cce_cluster \
  region="<region>" cluster_name="<cluster-name>" cluster_type=Turbo \
  flavor_id="<cluster-flavor>" vpc_id="<vpc-id>" subnet_id="<node-subnet-id>" \
  eni_subnet_id="<pod-subnet-id>" project_id="<project-id>" confirmation_token="<confirmation-token>"

# Read-only node-pool preparation; add the user's chosen values to complete the preview.
python3 scripts/huawei-cloud.py huawei_prepare_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" project_id="<project-id>"

# Preview an empty node pool. Use an existing SSH key pair when available.
python3 scripts/huawei-cloud.py huawei_create_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" project_id="<project-id>" \
  nodepool_name="<nodepool-name>" flavor="<node-flavor>" availability_zone="<availability-zone>" \
  root_volume_size=40 root_volume_type=SSD initial_node_count=0 \
  'data_volumes=[{"size":100,"type":"SSD"}]' ssh_key="<ssh-key-name>"

# After user confirmation, repeat the identical command and append:
# confirmation_token="<token-from-preview>"

# Increase by two nodes: preview, then execute the returned desired total after confirmation.
python3 scripts/huawei-cloud.py huawei_prepare_cce_nodepool_resize \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" add_count=2
# Use the node_count returned by the preview, not the add_count, below.
python3 scripts/huawei-cloud.py huawei_resize_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" node_count="<desired-total>" expected_node_count="<current-count>"
# After explicit user confirmation, repeat the same command with the preview token.
python3 scripts/huawei-cloud.py huawei_resize_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" node_count="<desired-total>" expected_node_count="<current-count>" confirmation_token="<confirmation-token>"

# Preview creating one node directly; after confirmation repeat with confirmation_token.
python3 scripts/huawei-cloud.py huawei_create_cce_node \
  region="<region>" cluster_id="<cluster-id>" flavor="<node-flavor>" \
  availability_zone="<availability-zone>" root_volume_size=40 root_volume_type=SSD node_count=1 \
  'data_volumes=[{"size":100,"type":"SSD"}]' ssh_key="<ssh-key-name>"
```

Add `project_id` and the explicit credential flags to each command when needed. Creating clusters, nodes, EIPs, or cloud disks may incur charges.
