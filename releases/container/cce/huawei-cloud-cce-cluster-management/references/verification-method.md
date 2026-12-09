# Feature Verification Steps

## Overview

Functional verification process for the CCE cluster management skill (hcloud + kubectl cce architecture). Run these checks before relying on the skill in a new
environment.

## Verification Checklist

| No. | Verification Item                         | Command                                                                      |
| --- | ----------------------------------------- | ---------------------------------------------------------------------------- |
| 1   | hcloud version (≥ 7.2)                    | `hcloud version`                                                             |
| 2   | kubectl + kubectl-cce plugin installed    | `kubectl cce --help`                                                         |
| 3   | Credentials available                     | Check presence only; never print AK, SK or token values                      |
| 4   | hcloud → CCE connectivity                 | `hcloud CCE ListClusters --cli-region="<region>"`                            |
| 5   | Query cluster list                        | `huawei_list_cce_clusters region="<region>"`                                 |
| 6   | Query node list                           | `huawei_list_cce_nodes region="<region>" cluster_id=xxx`                     |
| 7   | Query node pool list                      | `huawei_list_cce_nodepools region="<region>" cluster_id=xxx`                 |
| 8   | Get kubeconfig                            | `huawei_get_cce_kubeconfig region="<region>" cluster_id=xxx`                 |
| 9   | Node scheduling status (kubectl cce path) | `huawei_cce_node_status region="<region>" cluster_id=xxx node_name=xxx`      |

## Verification Steps

### Step 1: Toolchain Check

```bash
# hcloud must be 7.2+
hcloud version

# kubectl + kubectl-cce plugin for node scheduling operations
kubectl cce --help

# Python SDK retained for create-cluster / create-nodepool fallback
python3 -c "import huaweicloudsdkcce; print('cce sdk ok')"
openssl passwd -help
python3 -c "import yaml; print('pyyaml ok')"
```

### Step 2: Credential Check

```bash
# Check presence only when using environment credentials
[ -n "${HW_ACCESS_KEY:-}" ] && [ -n "${HW_SECRET_KEY:-}" ] && echo "AK/SK present" || echo "AK/SK missing"

# Temporary credentials (optional) — must be set together with AK/SK
[ -n "${HW_SECURITY_TOKEN:-}" ] && echo "Security token present" || echo "Security token not set"
```

Expected: only presence or absence is visible. If `HW_SECURITY_TOKEN` is set, all three must be set together.

> **Mode note:** Step 2 assumes env-var mode. In sandbox injection mode, the LLM/verifier side may not see `HW_ACCESS_KEY` (it is injected at the execution
> entry). Skip the echo pre-check there; instead run a read-only kubectl-cce call and let the runtime inject
> `--cli-access-key`/`--cli-secret-key`/`--cli-security-token`. See [troubleshooting.md](troubleshooting.md) §16 for failure localization.

### Step 3: hcloud Connectivity Test

```bash
# Direct hcloud call — confirms credentials + network + region
hcloud CCE ListClusters --cli-region="<region>"
```

Expected: JSON cluster list (possibly empty) with no `[NETWORK_ERROR]` / `[OPENAPI_ERROR]` tags.

### Step 4: Verify Query Functions

```bash
# Query cluster list via the skill
python3 huawei-cloud.py huawei_list_cce_clusters region="<region>"

# Expected: returns cluster list including cluster_id, name, status
```

### Step 5: Verify kubectl Path (Node Status)

```bash
# Exercises the full kubectl cce path: kubectl cce --cce-insecure-upstream-tls=true --cluster-id <cluster-id> --project-id <project-id> get node
python3 huawei-cloud.py huawei_cce_node_status \
  region="<region>" \
  cluster_id=<cluster_id> \
  node_name=<node_name>

# Expected: returns "schedulable": true/false and "ready": true/false
```

If this fails, isolate the kubeconfig step:

```bash
hcloud CCE CreateKubernetesClusterCert \
  --cli-region="<region>" \
  --cli-access-key="$HW_ACCESS_KEY" --cli-secret-key="$HW_SECRET_KEY" \
  --cluster_id=<cluster_id> --duration=30d \
  --cli-output=json
# Manual test with kubectl cce
HW_ACCESS_KEY=<AK> HW_SECRET_KEY=<SK> HW_SECURITY_TOKEN=<token> \
  kubectl cce --cce-insecure-upstream-tls=true --cluster-id <id> --region <region> --project-id <pid> get nodes
```

### Step 6: Verify Dangerous Operation Confirmation Mechanism

```bash
# Call delete command WITHOUT confirm parameter
python3 huawei-cloud.py huawei_delete_cce_cluster \
  region="<region>" \
  cluster_id=xxx

# Expected: returns preview + warning + requires_confirmation: true, does NOT execute deletion
```

## Example

```bash
# Complete verification flow
hcloud version                                         # 1. toolchain
hcloud CCE ListClusters --cli-region="<region>"        # 2. connectivity
python3 huawei-cloud.py huawei_list_cce_clusters region="<region>"
python3 huawei-cloud.py huawei_list_cce_nodes region="<region>" cluster_id=<cluster_id>
python3 huawei-cloud.py huawei_cce_node_status region="<region>" cluster_id=<cluster_id> node_name=<node_name>
```
