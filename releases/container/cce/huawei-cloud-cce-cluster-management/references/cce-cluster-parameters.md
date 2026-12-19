# Cluster Creation Parameter Reference

## Overview

Detailed parameters required for creating CCE clusters, node pools, and nodes, including key constraints such as Turbo clusters, the three-level node login
priority, password salting/encryption, and ENI flavor compatibility.

## Required Cluster Parameters

| Parameter         | Description           | Example Value                                                                                                                    |
| ----------------- | --------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `region`          | Huawei Cloud region   | `cn-north-4`                                                                                                                     |
| `cluster_name`    | Cluster name          | `my-cluster`                                                                                                                     |
| `flavor_id`       | Cluster specification | `cce.s1.small`; required for confirmation                                                                                        |
| `vpc_id`          | VPC ID                | `vpc-xxx`                                                                                                                        |
| `subnet_id`       | Subnet ID             | `subnet-xxx`                                                                                                                     |

## Optional Cluster Parameters

| Parameter                | Description                   | Default Value                     |
| ------------------------ | ----------------------------- | --------------------------------- |
| `cluster_type`           | Cluster category              | `Turbo`; `VirtualMachine` is an alias for `CCE` |
| `cluster_version`        | Kubernetes version            | API-selected when omitted         |
| `container_network_type` | Container network type        | `eni` (Turbo)                     |
| `container_network_cidr` | Container network CIDR        | Auto-assigned                     |
| `eni_subnet_id`          | ENI subnet ID (Turbo cluster) | Empty (falls back to `subnet_id`) |
| `description`            | Cluster description           | Empty                             |
| `service_network_cidr`   | Service network CIDR (IPv4)   | Empty (API default)               |

> **Default change:** the skill now defaults `container_network_type` to `eni` (Turbo), previously `overlay_l2`. Turbo clusters provide better performance via
> ENI network integration.

### Turbo Cluster

When creating a CCE Turbo (ENI network) cluster, set:

- `cluster_type=Turbo` (the default; the script sets `spec.category` to `Turbo`)
- `container_network_type=eni` (the default)
- `flavor_id` identifies the cluster specification, for example `cce.s1.small`; use a specification supported in the target region and cluster category.

For Turbo clusters, the skill resolves `neutron_subnet_id` via
`hcloud VPC ShowSubnet` (using `eni_subnet_id` if provided, otherwise `subnet_id`) and attaches it to the request.

## Cluster Specifications

`flavor_id` sets the CCE cluster specification, not the ECS node flavor. Confirm the available cluster specifications and their capacity and availability characteristics for the target region and category before selection. The guarded creation entry point requires a chosen specification before it issues a confirmation token. Node and node-pool creation use a separate `flavor` parameter, for example `c7.large.2`.

## Node Pool Creation Parameters

### Required Parameters

| Parameter            | Description           | Example Value     |
| -------------------- | --------------------- | ----------------- |
| `region`             | Huawei Cloud region   | `cn-north-4`      |
| `cluster_id`         | Cluster ID            | `xxx`             |
| `nodepool_name`      | Node pool name        | `dev-worker-pool` |
| `flavor`             | Node specification    | `c7.large.2`      |
| `availability_zone`  | Availability zone     | `cn-north-4a`     |
| `root_volume_size`   | System disk size (GB) | `40`              |
| `root_volume_type`   | System disk type      | `GPSSD`           |

### Login Authentication — Three-Level Priority

The node login credential is resolved by `common.resolve_node_login` with the following priority:

| Priority     | Source                                   | Notes                                                                                                  |
| ------------ | ---------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| 1 (highest)  | `ssh_key` parameter                      | SSH key pair name. Mutually exclusive with password.                                                   |
| 2            | `password` parameter                     | Raw node login password passed per call (8–26 chars, ≥3 of: uppercase / lowercase / digits / special). |
| 3            | `CCE_NODE_PASSWORD` environment variable | Used when neither `ssh_key` nor `password` is provided.                                                |
| 4 (fallback) | Auto-generated random password           | Generated by the skill when none of the above is supplied.                                             |

> ⚠️ **The auto-generated password is NEVER returned in the tool response.** To access the node afterwards, reset the password via the CCE console or the ECS
> API. The success message only contains a hint to reset the password.

The raw password is never sent to the CCE API directly; the skill applies SHA-512 salted encryption + base64 encoding internally.

### `CCE_NODE_PASSWORD` Environment Variable

When creating nodes/node pools without `ssh_key` or a per-call `password`, the script reads the password from the `CCE_NODE_PASSWORD` environment variable:

```bash
export CCE_NODE_PASSWORD="your_password"
```

Password complexity requirements:

- Length: 8-26 characters
- Must include at least three of: uppercase letters, lowercase letters, digits, special characters
- Special characters: `!@$%^-_=+[]{}:,./?`

The script automatically validates password complexity and returns an error message if requirements are not met.

### Password Salting and Encryption

> **Important: The CCE API requires the password field to be SHA-512 salted encrypted and then base64 encoded. Raw passwords cannot be passed directly. The
> skill handles this automatically via `common.salt_password`.**

The skill uses SHA-512 crypt with 5000 rounds and base64-encodes the result. It tries the Python standard-library `crypt` module where supported, then OpenSSL `passwd -6`; it does not require `passlib`. If neither is available, use an SSH key or install a compatible OpenSSL.

### Optional Parameters

`initial_node_count` is optional and defaults to `1`. For node-pool resizing, use the separate required `node_count` parameter as the desired total size; see [Tool Parameters](tool-parameters.md).

| Parameter             | Description                        | Default Value                    |
| --------------------- | ---------------------------------- | -------------------------------- |
| `os_type`             | Operating system                   | `Huawei Cloud EulerOS 2.0`        |
| `data_volumes`        | Data volume configuration JSON     | Required for some specifications |
| `subnet_id`           | Subnet ID                          | Uses cluster subnet              |
| `autoscaling_enabled` | Enable autoscaling                 | `false`                          |
| `min_node_count`      | Minimum node count for autoscaling | Required when autoscaling is enabled |
| `max_node_count`      | Maximum node count for autoscaling | Required when autoscaling is enabled |

### Data Volumes (data_volumes)

Some node specifications (e.g., non-local disk types) **must have data volumes configured**, otherwise creation will fail. Format is a JSON array:

```bash
data_volumes='[{"size":100,"type":"SSD"}]'
```

### ENI Flavor Compatibility

> **Important: Node pools in Turbo (ENI network) clusters must use ENI-compatible flavors.**

Flavors that do not support ENI (such as `s6.large.2`, `c6.large.2`) will produce an error: `Flavor [xxx] 's subeni quota is 0, Eni network is not supported`

| Flavor Series                    | ENI Support      | Recommended Scenario           |
| -------------------------------- | ---------------- | ------------------------------ |
| `c7` series (e.g., `c7.large.2`) | ✅ Supported     | Recommended for Turbo clusters |
| `s7` series                      | ✅ Supported     | Turbo clusters                 |
| `s6` series (e.g., `s6.large.2`) | ❌ Not supported | Standard clusters only         |
| `c6` series (e.g., `c6.large.2`) | ❌ Not supported | Standard clusters only         |

Recommended for Turbo clusters: `c7` series (e.g., `c7.large.2`), `s7` series.

## Node Creation Parameters

Parameters for direct node creation (non-node pool) are essentially the same as node pool, with the additional:

| Parameter    | Description               | Default Value |
| ------------ | ------------------------- | ------------- |
| `node_count` | Number of nodes to create | `1`           |

The login credential uses the same three-level priority (`ssh_key` > `password` > `CCE_NODE_PASSWORD` > auto-generate), and the password is SHA-512 salted +
base64 encoded automatically.

## Kubernetes Versions

Common versions: `v1.27`, `v1.28`, `v1.29`, `v1.30`, `v1.31`

> **Recommended:** omit `cluster_version` so the API selects the latest supported version. Specify a version only when the user requires a specific one.

## Password Salting and Encryption

When creating nodes/node pools, the `password` field must be SHA-512 salted encrypted and then base64 encoded. Raw passwords cannot be passed directly. The
skill applies this automatically via `common.salt_password`.

### Salting Method

Reference: [CCE Password Salting and Encryption](https://support.huaweicloud.com/api-cce/add-salt.html)

The skill handles this automatically using system SHA-512 crypt or OpenSSL. Passwords are sent to OpenSSL through standard input, not command-line arguments.

### Password Complexity Requirements

- Length: 8-26 characters
- Must include at least three of: uppercase letters, lowercase letters, digits, special characters
- Special characters: `!@$%^-_=+[]{}:,./?`

## Example

Cluster, node-pool, and direct-node creation examples produce a preview. Only after explicit user confirmation, repeat the same command and credentials with `confirmation_token=<token>` from the preview. The token expires after five minutes and can be used once.

### Create a Cluster Using the Default Turbo Category

```bash
python3 huawei-cloud.py huawei_create_cce_cluster \
  region="<region>" \
  cluster_name=my-cluster \
  flavor_id=cce.s1.small \
  vpc_id=vpc-xxx \
  subnet_id=subnet-xxx
```

> `cluster_version` is omitted so the API picks the latest supported Kubernetes version.

### Create a Turbo Cluster

```bash
python3 huawei-cloud.py huawei_create_cce_cluster \
  region="<region>" \
  cluster_name=dev-turbo-cluster \
  cluster_type=Turbo \
  container_network_type=eni \
  flavor_id=cce.s1.small \
  vpc_id=vpc-xxx \
  subnet_id=subnet-xxx
```

> `container_network_type=eni` is the default; it is shown explicitly here for clarity.

### Create a Node Pool

```bash
# Option A: ssh_key (preferred when available)
python3 huawei-cloud.py huawei_create_cce_nodepool \
    region="<region>" \
    cluster_id=xxx \
    nodepool_name=dev-worker-pool \
    flavor=c7.large.2 \
    availability_zone=cn-north-4a \
    root_volume_size=40 \
    root_volume_type=GPSSD \
    initial_node_count=1 \
    'data_volumes=[{"size":100,"type":"SSD"}]' \
    ssh_key=KeyPair-dev

# Option B: password via env var
export CCE_NODE_PASSWORD="your_password"
python3 huawei-cloud.py huawei_create_cce_nodepool \
    region="<region>" \
    cluster_id=xxx \
    nodepool_name=dev-worker-pool \
    flavor=c7.large.2 \
    availability_zone=cn-north-4a \
    root_volume_size=40 \
    root_volume_type=GPSSD \
    initial_node_count=1 \
    'data_volumes=[{"size":100,"type":"SSD"}]'

# Option C: omit both — the skill auto-generates a strong password.
# The success message will instruct you to reset the node password to access nodes.
```

## Notes

- Cluster name: 1-63 characters, letters, digits, and hyphens
- VPC and subnet must exist in the specified region
- Cluster creation may take 5-15 minutes
- Cluster specification cannot be changed after creation
- Turbo cluster nodes must use ENI-compatible flavors (e.g., `c7` series)
- Non-local disk specifications must have data volumes configured
- The password field must be SHA-512 salted + base64 encoded; the skill handles this automatically
- The auto-generated password is never returned — reset it via the CCE console or ECS API to access nodes
