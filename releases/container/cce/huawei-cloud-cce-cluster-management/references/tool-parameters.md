# Tool Parameters

This reference describes the actual `scripts/huawei-cloud.py` dispatcher. Use `python3 scripts/huawei-cloud.py <tool> key=value ...` from the skill directory. Ordinary parameters use `key=value`, not `--key value`; the three credential flags are the exception. Quote JSON values as one shell argument. Do not put credential or password values in logs, reports, or shell history.

## Common Parameters

- `region`: pass the region from the user or conversation as `region="<region>"`. If the parameter is absent, the dispatcher tries `HW_REGION_NAME`; an explicitly empty region is invalid and does not fall back.
- `cluster_id`: required by cluster-scoped actions. Supply a verified UUID or an exact, unique cluster name; the dispatcher resolves and validates a supplied value before the action. Never broaden a failed scoped query.
- `project_id`: optional; explicit input takes priority. Without explicit credentials, supported project environment variables are tried next; otherwise credential resolution attempts discovery. Pass the target project's ID explicitly when known.
- Credentials: prefer explicit `--ak "<access-key>" --sk "<secret-key>"` and, for temporary credentials, `--security_token "<security-token>"`. These are aliases of `--cli-access-key`, `--cli-secret-key`, and `--cli-security-token`; flags also accept `--flag=value`. If omitted, supported environment credentials are used. Explicit credentials must be complete; conflicting aliases fail. Avoid exposing credentials in process listings.
- `confirm=true`: required for the destructive or disruptive actions indicated below, except cluster creation, which uses a one-use `confirmation_token`. Review the exact target and impact with the user before executing.
- A successful create, scale, delete, or lifecycle response may only mean the request was accepted. Query the resulting resource and wait for its actual state.

## Cluster Tools

| Tool | Required beyond `region` | Optional and behavior |
| --- | --- | --- |
| `huawei_prepare_cce_cluster` | None | Read-only preview. Lists candidates, checks existing names and VPC/subnet relationships, reports cluster quota and observed subnet IP counts when available, and marks unchecked items. Listed flavor and IP observations do not guarantee category compatibility, capacity or price. |
| `huawei_list_cce_clusters` | None | CCE list query filters may be passed as supported by the underlying hcloud API. |
| `huawei_create_cce_cluster` | `cluster_name`, `vpc_id`, `subnet_id`, `flavor_id` for confirmation | First call without `confirmation_token` to get a preview and one-use token. After user confirmation, repeat the same parameters and credentials with `confirmation_token=<token>`. Tokens expire after 300 seconds; changed inputs require a new preview. `cluster_type` defaults to `Turbo`; `container_network_type` defaults to `eni`; `eni_subnet_id` defaults to `subnet_id`; optional `cluster_version`, `availability_zone`, network CIDRs and `description`. `wait_seconds` defaults to `0`, with a maximum of `900`; `poll_interval_seconds` defaults to `15`. |
| `huawei_get_cce_cluster_status` | `cluster_id` | `wait_seconds=0` performs one read; `1..900` polls until ready, failed, or the deadline. `poll_interval_seconds` is `1..60` (default `15`). |
| `huawei_delete_cce_cluster` | `cluster_id`, `confirm=true` | Deletion is irreversible; verify affected nodes and storage. |
| `huawei_hibernate_cce_cluster` | `cluster_id`, `confirm=true` | Check cloud API completion and node state separately. |
| `huawei_awake_cce_cluster` | `cluster_id` | Check the cluster's resulting state; do not assume nodes are started. |
| `huawei_get_cce_kubeconfig` | `cluster_id` | `duration` is certificate validity in days, default `30`; handle returned credentials as sensitive. |
| `huawei_bind_cce_cluster_eip` | `cluster_id` | `eip_id`; otherwise the tool may select an unbound EIP or create a billable one. New-EIP options: `eip_name`, `bandwidth_size` (default `5`), `charge_mode` (default `traffic`), `eip_type` (default `5_bgp`). Confirm the chosen EIP or creation and cost with the user first. |
| `huawei_unbind_cce_cluster_eip` | `cluster_id` | No `eip_id` is required by the handler; confirm the impact before unbinding. |

Cluster `flavor_id` is not an ECS instance flavor. Node and node-pool creation use `flavor`, such as `c7.xlarge.2`, separately.

## Node Pool Tools

| Tool | Required beyond `region`, `cluster_id` | Optional and behavior |
| --- | --- | --- |
| `huawei_prepare_cce_nodepool` | None | Read-only preview. Accepts node-pool creation parameters and suggests the cluster host subnet when omitted. Lists availability zones and up to the first 50 ECS flavors when missing; lists may be incomplete and do not establish compatibility or stock. Shows missing choices and never returns a password. It does not verify storage compatibility or quota. |
| `huawei_prepare_cce_nodepool_resize` | None | Read-only preview. With no `nodepool_id`, lists candidate pools. Otherwise supply exactly one of `node_count` (desired total), `add_count`, or `remove_count`; the latter two must be positive. It rejects ambiguous names, unknown counts and unstable pools. Recheck after user confirmation and before execution. |
| `huawei_list_cce_nodepools` | None | Inspect returned node-pool IDs, names, current and desired sizes before a change. |
| `huawei_create_cce_nodepool` | `nodepool_name`, `flavor`, `availability_zone`, `root_volume_size`, `root_volume_type` | `initial_node_count` (integer, default `1`); `os_type` (default `Huawei Cloud EulerOS 2.0`); `data_volumes` (JSON array); `subnet_id`; `ssh_key`; `password`; `autoscaling_enabled` (default `false`); `min_node_count`, `max_node_count` when autoscaling is enabled. Do not substitute `node_count` for `initial_node_count`. |
| `huawei_resize_cce_nodepool` | `nodepool_id`, `node_count`, `confirm=true` | `nodepool_id` must resolve uniquely by exact name or UUID. `node_count` is the desired **total** size, not a delta. Pass the preflight current count as `expected_node_count` to recheck it before scaling. This recheck and the cloud scale request are not atomic. |
| `huawei_delete_cce_nodepool` | `nodepool_id`, `confirm=true` | `nodepool_id` may be an exact name or UUID; verify the consequences for nodes and workloads. |

## Node Tools

| Tool | Required beyond `region`, `cluster_id` | Optional and behavior |
| --- | --- | --- |
| `huawei_list_cce_nodes`, `huawei_get_cce_nodes` | None | Both call CCE `ListNodes`. |
| `huawei_create_cce_node` | `flavor`, `availability_zone`, `root_volume_size`, `root_volume_type` | `node_count` (integer, default `1`); `os_type` (default `Huawei Cloud EulerOS 2.0`); `data_volumes` (JSON array); `subnet_id`; `ssh_key`; `password`. |
| `huawei_delete_cce_node` | `node_id`, `confirm=true` | Supply the CCE node ID; verify cloud instance and disk cleanup separately. |
| `huawei_cce_node_cordon`, `huawei_cce_node_uncordon`, `huawei_cce_node_drain` | `node_name`, `confirm=true` | Supply the exact Kubernetes node name; drain may be blocked by PodDisruptionBudgets. |
| `huawei_cce_node_status` | `node_name` | Read-only; uses the exact Kubernetes node name. |

`data_volumes` is a JSON array, for example `'data_volumes=[{"size":100,"type":"SSD"}]'`; `size` is in GiB and `type` is the volume type sent to CCE. Verify whether data volumes and the requested volume type are supported for the chosen node flavor. Login priority is `ssh_key`, then `password`, then `CCE_NODE_PASSWORD`, then an automatically generated password. The generated password is not returned; resetting it is required for later password login.

## Addon And Network Tools

| Tool | Required beyond `region` | Optional and behavior |
| --- | --- | --- |
| `huawei_list_cce_addons` | `cluster_id` | List installed addon instances. |
| `huawei_get_cce_addon_detail` | `cluster_id`, `addon_id` | `addon_id` is the addon instance ID. |
| `huawei_install_cce_addon` | `cluster_id`, `addon_template_name` | `addon_version`; `values` as a JSON object. Obtain required values from the relevant addon template. |
| `huawei_update_cce_addon` | `cluster_id`, `addon_id`, `addon_template_name` | `addon_version`; `values` as a JSON object. Check the current configuration and upgrade requirements first. |
| `huawei_uninstall_cce_addon` | `cluster_id`, `addon_id`, `confirm=true` | Confirm impact and check completion. |
| `huawei_list_vpc` | None | VPC filters supported by the underlying hcloud API may be passed. |
| `huawei_list_vpc_subnets` | None | `vpc_id` can narrow the results. |
| `huawei_list_eips` | None | Lists EIPs; does not bind one. |
| `huawei_delete_eip` | `publicip_id`, `confirm=true` | Destructive: only delete the identified EIP after explicit confirmation. |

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

# Create an empty node pool. Use an existing SSH key pair when available.
python3 scripts/huawei-cloud.py huawei_create_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" project_id="<project-id>" \
  nodepool_name="<nodepool-name>" flavor="<node-flavor>" availability_zone="<availability-zone>" \
  root_volume_size=40 root_volume_type=SSD initial_node_count=0 \
  'data_volumes=[{"size":100,"type":"SSD"}]' ssh_key="<ssh-key-name>"

# Increase by two nodes: preview, then execute the returned desired total after confirmation.
python3 scripts/huawei-cloud.py huawei_prepare_cce_nodepool_resize \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" add_count=2
# Use the node_count returned by the preview, not the add_count, below.
python3 scripts/huawei-cloud.py huawei_resize_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" node_count="<desired-total>" expected_node_count="<current-count>"
python3 scripts/huawei-cloud.py huawei_resize_cce_nodepool \
  region="<region>" cluster_id="<cluster-id>" nodepool_id="<nodepool-id>" node_count="<desired-total>" expected_node_count="<current-count>" confirm=true

# Create one node directly; node_count is the number to create in this operation.
python3 scripts/huawei-cloud.py huawei_create_cce_node \
  region="<region>" cluster_id="<cluster-id>" flavor="<node-flavor>" \
  availability_zone="<availability-zone>" root_volume_size=40 root_volume_type=SSD node_count=1 \
  'data_volumes=[{"size":100,"type":"SSD"}]' ssh_key="<ssh-key-name>"
```

Add `project_id` and the explicit credential flags to each command when needed. Creating clusters, nodes, EIPs, or cloud disks may incur charges.
