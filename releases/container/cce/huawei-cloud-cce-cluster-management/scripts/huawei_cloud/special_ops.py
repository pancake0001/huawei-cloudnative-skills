"""Special-case tool functions for CCE cluster management.

These functions have real logic beyond a simple hcloud call:
- Multi-call chains (bind EIP, name->UID resolution)
- Password salting + resolve_node_login
- kubectl subprocess (node scheduling)
- SDK fallback (create cluster/nodepool — hcloud metadata defect)
"""

import json
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Dict, Optional

from .hcloud_runner import resolve_credentials, run, run_with_body, kubectl_cce
from .common import resolve_node_login, create_cce_client
from . import confirmation


def _update_pool_context(params):
    region, cluster = params['region'], params['cluster_id']
    ctx = resolve_credentials(params.get('ak'), params.get('sk'), params.get('project_id'), region)
    if not ctx.ak or not ctx.sk or not ctx.project_id:
        return None, None, None, {'success': False, 'error': 'Valid AK/SK and a resolved project_id are required'}
    result = run(ctx, region, 'CCE', 'ListNodePools', {'cluster_id': cluster})
    if not result.get('success'):
        return None, None, None, result
    items = (result.get('data') or {}).get('items')
    if not isinstance(items, list):
        return None, None, None, {'success': False, 'error': 'CCE ListNodePools returned an unexpected response'}
    matches = [p for p in items if params['nodepool_id'] in ((p.get('metadata') or {}).get('uid'), (p.get('metadata') or {}).get('name'))]
    if len(matches) != 1 or not (matches[0].get('metadata') or {}).get('uid'):
        return None, None, None, {'success': False, 'error': 'nodepool_id must match exactly one node pool'}
    uid = matches[0]['metadata']['uid']
    result = run(ctx, region, 'CCE', 'ShowNodePool', {'cluster_id': cluster, 'nodepool_id': uid})
    if not result.get('success'):
        return None, None, None, result
    pool = result.get('data') or {}
    if not isinstance(pool.get('spec'), dict):
        return None, None, None, {'success': False, 'error': 'ShowNodePool returned no node-pool specification'}
    return ctx, uid, pool, None


def _update_pool_submit(params, action, ctx, uid, pool, body, before, after, risk='R1'):
    binding = {**params, '_pool_uid': uid, '_observed_spec': pool['spec'], '_pool_metadata': pool.get('metadata'), '_update_body': body}
    try:
        if not params.get('confirmation_token'):
            return {'success': False, 'status': 'preview', 'requires_confirmation': True, 'risk_level': risk,
                    'preview': {'cluster_id': params['cluster_id'], 'nodepool_id': uid, 'before': before, 'after': after,
                                'ignore_initial_node_count': True, 'warning': 'Changes can affect scheduling, node scaling and charges. Verify the target and impact.'},
                    'confirmation_token': confirmation.issue(action, binding, ctx), 'expires_in_seconds': confirmation.TTL_SECONDS}
        confirmation.consume(params['confirmation_token'], action, binding, ctx)
    except (OSError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}
    result = run_with_body(ctx, params['region'], 'CCE', 'UpdateNodePool', body,
                           {'cluster_id': params['cluster_id'], 'nodepool_id': uid, 'project_id': ctx.project_id})
    if not result.get('success'):
        return {**result, 'status': 'unknown', 'hint': 'Inspect the node pool before retrying; the request may have reached CCE.'}
    check = run(ctx, params['region'], 'CCE', 'ShowNodePool', {'cluster_id': params['cluster_id'], 'nodepool_id': uid})
    observed = check.get('data') or {} if check.get('success') else {}
    observed_spec = observed.get('spec') or {}
    template = observed_spec.get('nodeTemplate') or {}
    if not isinstance(template, dict):
        template = {}
    verification = {'status': 'observed' if isinstance(observed.get('spec'), dict) else 'unavailable'}
    if verification['status'] == 'observed':
        verification['observed'] = {'name': (observed.get('metadata') or {}).get('name'),
                                    'autoscaling': observed_spec.get('autoscaling'),
                                    'labels': template.get('k8sTags'), 'taints': template.get('taints'),
                                    'extension_scale_groups': observed_spec.get('extensionScaleGroups'),
                                    'desired_node_count': observed_spec.get('initialNodeCount')}
    return {'success': True, 'status': 'accepted', 'cluster_id': params['cluster_id'], 'nodepool_id': uid,
            'verification': verification,
            'message': 'Update accepted; compare the observed configuration with the preview. The update may still be in progress.'}


def _nonnegative_int(value, name):
    if not re.fullmatch(r'[0-9]+', str(value)):
        raise ValueError(f'{name} must be a non-negative integer')
    number = int(value)
    if number > 2147483647:
        raise ValueError(f'{name} is too large')
    return number


def update_node_pool(params: Dict[str, str]) -> Dict[str, Any]:
    """Update explicitly selected pool metadata, autoscaling, labels or taints."""
    fields = {'new_name', 'autoscaling_enabled', 'min_node_count', 'max_node_count', 'autoscaling_priority', 'scale_down_cooldown', 'labels', 'label_sync_policy', 'taints', 'taint_sync_policy'}
    allowed = fields | {'region', 'cluster_id', 'project_id', 'nodepool_id', 'confirmation_token', '_action', 'ak', 'sk'}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {'success': False, 'error': 'Unsupported parameters: ' + ', '.join(unknown)}
    if not fields.intersection(params):
        return {'success': False, 'error': 'At least one update field is required'}
    ctx, uid, pool, error = _update_pool_context(params)
    if error:
        return error
    spec = pool['spec']
    body = {'kind': 'NodePool', 'apiVersion': 'v3', 'spec': {'ignoreInitialNodeCount': True}}
    before, after = {}, {}
    try:
        if 'new_name' in params:
            name = params['new_name']
            if not re.fullmatch(r'[a-z](?:[a-z0-9-]{0,48}[a-z0-9])?', name):
                raise ValueError('new_name must be 1-50 lowercase letters, digits or hyphens, starting with a letter and ending with a letter or digit')
            body['metadata'] = {'name': name}
            before['name'], after['name'] = (pool.get('metadata') or {}).get('name'), name
        auto_fields = {'autoscaling_enabled': 'enable', 'min_node_count': 'minNodeCount', 'max_node_count': 'maxNodeCount', 'autoscaling_priority': 'priority', 'scale_down_cooldown': 'scaleDownCooldownTime'}
        requested = {k: v for k, v in auto_fields.items() if k in params}
        if requested:
            current = spec.get('autoscaling')
            if not isinstance(current, dict):
                raise ValueError('Current autoscaling configuration is unavailable; cannot safely perform a partial update')
            changes = {}
            for key, target in requested.items():
                if key == 'autoscaling_enabled':
                    if params[key].lower() not in ('true', 'false'):
                        raise ValueError('autoscaling_enabled must be true or false')
                    changes[target] = params[key].lower() == 'true'
                else:
                    changes[target] = _nonnegative_int(params[key], key)
            effective = {**current, **changes}
            low, high = effective.get('minNodeCount'), effective.get('maxNodeCount')
            if effective.get('enable') and (not isinstance(low, int) or isinstance(low, bool) or not isinstance(high, int) or isinstance(high, bool)):
                raise ValueError('A known min_node_count and max_node_count are required when autoscaling is enabled')
            if low is not None and high is not None and (not isinstance(low, int) or not isinstance(high, int) or low > high):
                raise ValueError('min_node_count cannot exceed max_node_count')
            supported = {'enable', 'minNodeCount', 'maxNodeCount', 'priority', 'scaleDownCooldownTime', 'scaleDownUnneededTime', 'scaleDownUtilizationThreshold'}
            if any(key not in supported and value is not None for key, value in current.items()):
                raise ValueError('Current autoscaling contains unsupported fields; refusing a potentially destructive update')
            body['spec']['autoscaling'] = {key: value for key, value in effective.items() if key in supported and value is not None}
            before['autoscaling'], after['autoscaling'] = current, effective
        template = spec.get('nodeTemplate') or {}
        if not isinstance(template, dict):
            raise ValueError('Current node template has an unexpected format')
        for key, policy, api_field, api_policy, typ in [('labels', 'label_sync_policy', 'k8sTags', 'labelPolicyOnExistingNodes', dict), ('taints', 'taint_sync_policy', 'taints', 'taintPolicyOnExistingNodes', list)]:
            if (key in params) != (policy in params):
                raise ValueError(f'{key} and {policy} must be supplied together')
            if key not in params:
                continue
            if params[policy] not in ('refresh', 'ignore'):
                raise ValueError(f'{policy} must be refresh or ignore')
            value = json.loads(params[key])
            if not isinstance(value, typ):
                raise ValueError(f'{key} must be a JSON {"object" if typ is dict else "array"}')
            if key == 'labels' and any(not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()):
                raise ValueError('labels must contain string keys and values')
            if key == 'taints' and any(not isinstance(t, dict) or not isinstance(t.get('key'), str) or not t['key'] or t.get('effect') not in ('NoSchedule', 'PreferNoSchedule', 'NoExecute') or not isinstance(t.get('value', ''), str) or set(t) - {'key', 'value', 'effect'} for t in value):
                raise ValueError('taints must contain key, optional value, and a valid effect')
            body['spec'].setdefault('nodeTemplate', {})[api_field] = value
            body['spec'][api_policy] = params[policy]
            before[key], after[key] = template.get(api_field), value
            before[policy], after[policy] = spec.get(api_policy), params[policy]
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return {'success': False, 'error': str(exc)}
    return _update_pool_submit(params, 'huawei_update_cce_nodepool', ctx, uid, pool, body, before, after)


def _change_nodepool_scale_group(params, delete=False):
    fields = set() if delete else {'flavor', 'availability_zone', 'autoscaling_enabled', 'min_node_count', 'max_node_count', 'autoscaling_priority'}
    allowed = fields | {'region', 'cluster_id', 'project_id', 'nodepool_id', 'scale_group_id', 'confirmation_token', '_action', 'ak', 'sk'}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {'success': False, 'error': 'Unsupported parameters: ' + ', '.join(unknown)}
    if not delete and not fields.intersection(params):
        return {'success': False, 'error': 'Provide at least one scale group update field'}
    if any(not params[k].strip() for k in fields.intersection(params)):
        return {'success': False, 'error': 'flavor and availability_zone cannot be empty'}
    ctx, uid, pool, error = _update_pool_context(params)
    if error:
        return error
    groups = pool['spec'].get('extensionScaleGroups')
    if not isinstance(groups, list):
        return {'success': False, 'error': 'No extension scale group list is available; refusing update'}
    existing = []
    for group in groups:
        metadata = group.get('metadata') if isinstance(group, dict) else None
        group_spec = group.get('spec') if isinstance(group, dict) else None
        if not isinstance(metadata, dict) or not metadata.get('uid') or not metadata.get('name') or not isinstance(group_spec, dict):
            return {'success': False, 'error': 'Existing scale group cannot be preserved safely; no update was sent'}
        existing.append({'metadata': {'name': metadata['name'], 'uid': metadata['uid']}, 'spec': group_spec})
    if len({g['metadata']['uid'] for g in existing}) != len(existing) or len({g['metadata']['name'] for g in existing}) != len(existing):
        return {'success': False, 'error': 'Duplicate extension scale group identities; refusing update'}
    matches = [g for g in existing if params['scale_group_id'] in (g['metadata']['uid'], g['metadata']['name'])]
    if len(matches) != 1:
        return {'success': False, 'error': 'scale_group_id must match exactly one extension scale group; default group cannot be changed'}
    target = matches[0]
    if not delete and (('flavor' in params and params['flavor'] != target['spec'].get('flavor')) or ('availability_zone' in params and params['availability_zone'] != target['spec'].get('az'))):
        return {'success': False, 'error': 'Changing an existing extension group flavor or availability zone is not supported by this tool: CCE rejected these changes in validation. Consider adding a new extension group after reviewing cost and impact.'}
    remaining = [g for g in existing if g['metadata']['uid'] != target['metadata']['uid']]
    if delete:
        after = None
    else:
        updated_spec = dict(target['spec'])
        if 'flavor' in params:
            updated_spec['flavor'] = params['flavor']
        if 'availability_zone' in params:
            updated_spec['az'] = params['availability_zone']
        auto_map = {'autoscaling_enabled': 'enable', 'min_node_count': 'minNodeCount', 'max_node_count': 'maxNodeCount', 'autoscaling_priority': 'extensionPriority'}
        requested = {k: v for k, v in auto_map.items() if k in params}
        if requested:
            current = updated_spec.get('autoscaling')
            if not isinstance(current, dict):
                return {'success': False, 'error': 'Current scale group autoscaling is unavailable; cannot safely perform a partial update'}
            changes = {}
            try:
                for key, api_key in requested.items():
                    if key == 'autoscaling_enabled':
                        if params[key].lower() not in ('true', 'false'):
                            raise ValueError('autoscaling_enabled must be true or false')
                        changes[api_key] = params[key].lower() == 'true'
                    else:
                        changes[api_key] = _nonnegative_int(params[key], key)
                effective = {**current, **changes}
                low, high = effective.get('minNodeCount'), effective.get('maxNodeCount')
                if effective.get('enable') and (not isinstance(low, int) or isinstance(low, bool) or not isinstance(high, int) or isinstance(high, bool) or low < 1 or low > high):
                    raise ValueError('Enabled extension autoscaling requires 1 <= min_node_count <= max_node_count')
                if low is not None and high is not None and (not isinstance(low, int) or not isinstance(high, int) or low > high):
                    raise ValueError('min_node_count cannot exceed max_node_count')
                updated_spec['autoscaling'] = effective
            except (ValueError, TypeError) as exc:
                return {'success': False, 'error': str(exc)}
        after = {'metadata': target['metadata'], 'spec': updated_spec}
        remaining = [after if g['metadata']['uid'] == target['metadata']['uid'] else g for g in existing]
    body = {'kind': 'NodePool', 'apiVersion': 'v3', 'spec': {'ignoreInitialNodeCount': True, 'extensionScaleGroups': remaining}}
    action = 'huawei_delete_cce_nodepool_scale_group' if delete else 'huawei_update_cce_nodepool_scale_group'
    return _update_pool_submit(params, action, ctx, uid, pool, body, target, after, 'R0' if delete else 'R1')


def update_nodepool_scale_group(params):
    return _change_nodepool_scale_group(params)


def delete_nodepool_scale_group(params):
    return _change_nodepool_scale_group(params, delete=True)


def add_nodepool_scale_group(params: Dict[str, str]) -> Dict[str, Any]:
    """Add one extension scale group without changing desired node count."""
    allowed = {"region", "cluster_id", "project_id", "nodepool_id", "scale_group_name", "flavor", "availability_zone", "autoscaling_enabled", "min_node_count", "max_node_count", "autoscaling_priority", "confirmation_token", "_action", "ak", "sk"}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {"success": False, "error": "Unsupported parameters: " + ", ".join(unknown)}
    name = params["scale_group_name"]
    if name == "default" or not re.fullmatch(r"[a-z](?:[a-z0-9-]{0,54}[a-z0-9])?", name):
        return {"success": False, "error": "scale_group_name must be 1-56 lowercase letters, digits or hyphens, starting with a letter and ending with a letter or digit; default is reserved"}
    if not params["flavor"].strip():
        return {"success": False, "error": "flavor is required"}
    region, cluster_id = params["region"], params["cluster_id"]
    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk or not ctx.project_id:
        return {"success": False, "error": "Valid AK/SK and a resolved project_id are required"}
    result = run(ctx, region, "CCE", "ListNodePools", {"cluster_id": cluster_id})
    if not result.get("success"):
        return result
    items = (result.get("data") or {}).get("items")
    if not isinstance(items, list):
        return {"success": False, "error": "CCE ListNodePools returned an unexpected response"}
    matches = [p for p in items if params["nodepool_id"] in ((p.get("metadata") or {}).get("uid"), (p.get("metadata") or {}).get("name"))]
    if len(matches) != 1 or not (matches[0].get("metadata") or {}).get("uid"):
        return {"success": False, "error": "nodepool_id must match exactly one node pool"}
    uid = matches[0]["metadata"]["uid"]
    result = run(ctx, region, "CCE", "ShowNodePool", {"cluster_id": cluster_id, "nodepool_id": uid})
    if not result.get("success"):
        return result
    pool = result.get("data") or {}
    spec = pool.get("spec")
    if not isinstance(spec, dict):
        return {"success": False, "error": "ShowNodePool returned no node-pool specification"}
    groups = spec.get("extensionScaleGroups") or []
    if not isinstance(groups, list):
        return {"success": False, "error": "Unexpected extension scale group list"}
    existing = []
    for group in groups:
        metadata = group.get("metadata") if isinstance(group, dict) else None
        group_spec = group.get("spec") if isinstance(group, dict) else None
        if not isinstance(metadata, dict) or not metadata.get("uid") or not metadata.get("name") or not isinstance(group_spec, dict):
            return {"success": False, "error": "Existing scale group cannot be preserved safely; no update was sent"}
        if metadata["name"] == name:
            return {"success": False, "error": "A scale group with this name already exists"}
        existing.append({"metadata": {"name": metadata["name"], "uid": metadata["uid"]}, "spec": group_spec})
    new_spec = {"flavor": params["flavor"]}
    if params.get("availability_zone"):
        new_spec["az"] = params["availability_zone"]
    auto_map = {"autoscaling_enabled": "enable", "min_node_count": "minNodeCount", "max_node_count": "maxNodeCount", "autoscaling_priority": "extensionPriority"}
    if any(key in params for key in auto_map):
        try:
            autoscaling = {}
            for key, api_key in auto_map.items():
                if key not in params:
                    continue
                if key == "autoscaling_enabled":
                    if params[key].lower() not in ("true", "false"):
                        raise ValueError("autoscaling_enabled must be true or false")
                    autoscaling[api_key] = params[key].lower() == "true"
                else:
                    autoscaling[api_key] = _nonnegative_int(params[key], key)
            low, high = autoscaling.get("minNodeCount"), autoscaling.get("maxNodeCount")
            if autoscaling.get("enable") and (low is None or high is None or low < 1 or low > high):
                raise ValueError("Enabled extension autoscaling requires 1 <= min_node_count <= max_node_count")
            if low is not None and high is not None and low > high:
                raise ValueError("min_node_count cannot exceed max_node_count")
            new_spec["autoscaling"] = autoscaling
        except (TypeError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
    new_group = {"metadata": {"name": name}, "spec": new_spec}
    body = {"kind": "NodePool", "apiVersion": "v3", "spec": {"ignoreInitialNodeCount": True, "extensionScaleGroups": existing + [new_group]}}
    binding = {**params, "_pool_uid": uid, "_observed_groups": existing, "_pool_metadata": pool.get("metadata"), "_observed_autoscaling": spec.get("autoscaling"), "_observed_count": spec.get("initialNodeCount")}
    try:
        token = params.get("confirmation_token")
        if not token:
            return {"success": False, "requires_confirmation": True, "status": "preview", "risk_level": "R1", "preview": {"cluster_id": cluster_id, "nodepool_id": uid, "existing_groups": existing, "new_group": new_group, "ignore_initial_node_count": True, "warning": "Verify flavor availability, compatibility and pricing. Enabling autoscaling may create or remove nodes and incur costs."}, "confirmation_token": confirmation.issue("huawei_add_cce_nodepool_scale_group", binding, ctx), "expires_in_seconds": confirmation.TTL_SECONDS}
        confirmation.consume(token, "huawei_add_cce_nodepool_scale_group", binding, ctx)
    except (OSError, ValueError) as exc:
        return {"success": False, "error": str(exc)}
    result = run_with_body(ctx, region, "CCE", "UpdateNodePool", body, {"cluster_id": cluster_id, "nodepool_id": uid, "project_id": ctx.project_id})
    if not result.get("success"):
        return {**result, "status": "unknown", "hint": "Inspect the node pool before retrying; the request may have reached CCE."}
    return {"success": True, "status": "accepted", "cluster_id": cluster_id, "nodepool_id": uid, "scale_group_name": name, "message": "Update accepted; query the node pool to verify the new and existing groups."}


# ============================================================
# Cluster: create (hybrid hcloud+SDK), bind EIP (2-call)
# ============================================================

def create_cce_cluster(params: Dict[str, str]) -> Dict[str, Any]:
    """Create CCE cluster. Hybrid: hcloud VPC lookup + SDK creation (hcloud defect)."""
    region = params["region"]
    cluster_name = params["cluster_name"]
    vpc_id = params["vpc_id"]
    subnet_id = params["subnet_id"]
    cluster_version = params.get("cluster_version")  # None = API latest
    cluster_type = params.get("cluster_type", "Turbo")
    category = "CCE" if cluster_type in ("CCE", "VirtualMachine") else cluster_type
    if category not in ("CCE", "Turbo"):
        return {"success": False, "error": "cluster_type must be Turbo or CCE"}
    container_network_type = params.get("container_network_type", "eni")  # Turbo default
    container_network_cidr = params.get("container_network_cidr")
    service_network_cidr = params.get("service_network_cidr")
    flavor_id = params.get("flavor_id")
    description = params.get("description")
    eni_subnet_id = params.get("eni_subnet_id")

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    # Turbo (eni) default: resolve neutron_subnet_id via hcloud VPC
    neutron_id = None
    if container_network_type == "eni":
        subnet_to_query = eni_subnet_id or subnet_id
        vpc_result = run(ctx, region, "VPC", "ShowSubnet", {"subnet_id": subnet_to_query})
        if vpc_result["success"]:
            neutron_id = vpc_result["data"].get("subnet", {}).get("neutron_subnet_id")
        if not neutron_id:
            return {"success": False, "error": f"Failed to resolve neutron_subnet_id for subnet {subnet_to_query}"}

    # SDK fallback for cluster creation (hcloud defect)
    try:
        from huaweicloudsdkcce.v3 import (
            CreateClusterRequest, Cluster, ClusterMetadata, ClusterSpec,
            ContainerNetwork, HostNetwork, EniNetwork, NetworkSubnet, ServiceNetwork, MasterSpec,
        )

        client = create_cce_client(region, ctx.ak, ctx.sk, ctx.project_id, ctx.security_token)

        metadata = ClusterMetadata(name=cluster_name)
        if description:
            metadata.annotations = {"description": description}

        host_network = HostNetwork(vpc=vpc_id, subnet=subnet_id)
        container_network = ContainerNetwork(mode=container_network_type)
        if container_network_cidr:
            container_network.cidr = container_network_cidr

        cluster_spec = ClusterSpec(
            category=category,
            type="VirtualMachine",
            host_network=host_network,
            container_network=container_network,
        )
        if cluster_version:
            cluster_spec.version = cluster_version
        if flavor_id:
            cluster_spec.flavor = flavor_id
        if params.get("availability_zone"):
            cluster_spec.masters = [MasterSpec(availability_zone=params["availability_zone"])]
        if neutron_id:
            cluster_spec.eni_network = EniNetwork(subnets=[NetworkSubnet(subnet_id=neutron_id)])
        if service_network_cidr:
            cluster_spec.service_network = ServiceNetwork(i_pv4_cidr=service_network_cidr)

        body = Cluster(kind="Cluster", api_version="v3", metadata=metadata, spec=cluster_spec)
        request = CreateClusterRequest(body=body)
        response = client.create_cluster(request)

        cluster_id = getattr(response.metadata, 'uid', None) if hasattr(response, 'metadata') else None
        return {
            "success": True, "region": region, "action": "create_cce_cluster",
            "cluster_id": cluster_id, "cluster_name": cluster_name,
            "container_network_type": container_network_type,
            "message": "Cluster creation submitted successfully",
        }
    except Exception as e:
        return {"success": False, "error": str(e), "error_type": type(e).__name__}


def get_cce_cluster_status(params: Dict[str, str]) -> Dict[str, Any]:
    """Read or boundedly wait for the cloud cluster lifecycle state."""
    try:
        wait = int(params.get("wait_seconds", 0))
        interval = int(params.get("poll_interval_seconds", 15))
        if not 0 <= wait <= 900 or not 1 <= interval <= 60:
            raise ValueError("wait_seconds must be 0-900 and poll_interval_seconds must be 1-60")
    except (TypeError, ValueError) as exc:
        return {"success": False, "error": str(exc)}
    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), params["region"])
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}
    deadline = time.monotonic() + wait
    while True:
        timeout = min(30, max(1, deadline - time.monotonic())) if wait else 30
        result = run(ctx, params["region"], "CCE", "ShowCluster", {"cluster_id": params["cluster_id"]}, timeout=timeout)
        if not result.get("success"):
            return {"success": False, "status": "unknown", "cluster_id": params["cluster_id"], "error": result.get("error", "Cluster status query failed")}
        data = result.get("data") or {}
        state = data.get("status") if isinstance(data, dict) else None
        phase = state.get("phase") if isinstance(state, dict) else None
        if not phase:
            return {"success": False, "status": "unknown", "cluster_id": params["cluster_id"], "error": "Cluster response does not include status.phase"}
        status = "ready" if phase == "Available" else "failed" if phase in ("Unavailable", "Error", "Failed") else "in_progress"
        output = {"success": status != "failed", "status": status, "cluster_id": params["cluster_id"], "phase": phase}
        if status == "failed":
            output["conditions"] = state.get("conditions", [])
        if status != "in_progress" or wait == 0 or time.monotonic() >= deadline:
            return output
        time.sleep(min(interval, max(0, deadline - time.monotonic())))


def bind_cce_cluster_eip(params: Dict[str, str]) -> Dict[str, Any]:
    """Bind the explicitly selected existing EIP to a cluster."""
    region = params["region"]
    cluster_id = params["cluster_id"]
    eip_id = params.get("eip_id")
    if not eip_id:
        return {"success": False, "error": "eip_id is required; select an existing EIP explicitly"}

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    result = run(ctx, region, "CCE", "UpdateClusterEip", {
        "cluster_id": cluster_id, "spec.action": "bind", "spec.spec.id": eip_id,
    })
    if not result["success"]:
        return result

    # Step 3: Query cluster for public endpoint
    show = run(ctx, region, "CCE", "ShowCluster", {"cluster_id": cluster_id})
    public_url = None
    if show["success"]:
        for ep in show["data"].get("status", {}).get("endpoints", []):
            if ep.get("type") == "External":
                public_url = ep.get("url")
                break

    out = {
        "success": True, "region": region, "cluster_id": cluster_id,
        "action": "bind_cce_cluster_eip", "eip_id": eip_id,
        "eip_created": False,
        "message": "EIP bind request submitted; verify the cluster endpoint",
    }
    if public_url:
        out["public_endpoint"] = public_url
    return out


def unbind_cce_cluster_eip(params: Dict[str, str]) -> Dict[str, Any]:
    """Unbind EIP from cluster via UpdateClusterEip with spec.action=unbind."""
    region = params["region"]
    cluster_id = params["cluster_id"]

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    result = run(ctx, region, "CCE", "UpdateClusterEip", {
        "cluster_id": cluster_id, "spec.action": "unbind",
    })
    if result.get("success"):
        result["action"] = "unbind_cce_cluster_eip"
        result["region"] = region
        result["cluster_id"] = cluster_id
        result["message"] = "EIP unbind request submitted; verify the cluster endpoint"
    return result


def get_cce_kubeconfig(params: Dict[str, str]) -> Dict[str, Any]:
    """Get cluster kubeconfig via CreateKubernetesClusterCert.

    The API requires duration (integer days, 1-1827) or expire_at.
    Defaults to 30 days if not provided.
    """
    region = params["region"]
    cluster_id = params["cluster_id"]
    duration = params.get("duration", "30")

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    result = run(ctx, region, "CCE", "CreateKubernetesClusterCert", {
        "cluster_id": cluster_id, "duration": str(duration),
    })
    if result.get("success"):
        result["action"] = "get_cce_kubeconfig"
        result["region"] = region
        result["cluster_id"] = cluster_id
    return result


# ============================================================
# Node: create (hcloud + resolve_node_login), kubectl ops
# ============================================================

def create_cce_node(params: Dict[str, str]) -> Dict[str, Any]:
    """Create node via hcloud --param=value."""
    region = params["region"]
    cluster_id = params["cluster_id"]
    flavor = params["flavor"]
    availability_zone = params["availability_zone"]
    root_volume_size = int(params.get("root_volume_size", 40))
    root_volume_type = params.get("root_volume_type", "SSD")
    node_count = int(params.get("node_count", 1))
    os_type = params.get("os_type", "Huawei Cloud EulerOS 2.0")
    ssh_key = params.get("ssh_key")
    password = params.get("password")
    data_volumes = json.loads(params["data_volumes"]) if params.get("data_volumes") else None
    subnet_id = params.get("subnet_id")

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    login_config, was_auto = resolve_node_login(ssh_key, password)

    hcloud_params = {
        "cluster_id": cluster_id,
        "apiVersion": "v3",
        "kind": "Node",
        "metadata.name": f"node-{cluster_id[:8]}",
        "spec.flavor": flavor,
        "spec.az": availability_zone,
        "spec.os": os_type,
        "spec.count": str(node_count),
        "spec.rootVolume.size": str(root_volume_size),
        "spec.rootVolume.volumetype": root_volume_type,
    }
    if "sshKey" in login_config:
        hcloud_params["spec.login.sshKey"] = login_config["sshKey"]
    elif "userPassword" in login_config:
        hcloud_params["spec.login.userPassword.username"] = login_config["userPassword"]["username"]
        hcloud_params["spec.login.userPassword.password"] = login_config["userPassword"]["password"]
    if data_volumes:
        for i, dv in enumerate(data_volumes):
            hcloud_params[f"spec.dataVolumes.{i+1}.size"] = str(dv.get("size", 100))
            hcloud_params[f"spec.dataVolumes.{i+1}.volumetype"] = dv.get("type", "SSD")
    if subnet_id:
        hcloud_params["spec.nodeNicSpec.primaryNic.subnetId"] = subnet_id

    result = run(ctx, region, "CCE", "CreateNode", hcloud_params)
    if not result["success"]:
        return result

    msg = f"Node creation submitted for {node_count} node(s)"
    if was_auto:
        msg += ". Node login password was auto-generated. To access the node, reset the password via CCE console or ECS API."
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    metadata = data.get('metadata') if isinstance(data.get('metadata'), dict) else {}
    status = data.get('status') if isinstance(data.get('status'), dict) else {}
    items = data.get('items') if isinstance(data.get('items'), list) else []
    node_ids = [(item.get('metadata') or {}).get('uid') for item in items if isinstance(item, dict) and isinstance(item.get('metadata'), dict) and (item.get('metadata') or {}).get('uid')]
    if metadata.get('uid'):
        node_ids.append(metadata['uid'])
    return {
        "success": True, "region": region, "cluster_id": cluster_id,
        "action": "create_cce_node", "node_count": node_count, "node_ids": node_ids,
        "job_id": status.get('jobID') or status.get('jobId') or data.get('job_id'), "message": msg,
    }


def _inspect_node_pods(ctx, region: str, cluster_id: str, node_name: str) -> Dict[str, Any]:
    """Inspect each namespace separately; incomplete inspection must block drain."""
    deadline = time.monotonic() + 120

    def query(args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        result = kubectl_cce(ctx, region, cluster_id, args, timeout=min(15, max(1, remaining)))
        data = result.get('data') if result.get('success') else None
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            return None
        metadata = data.get('metadata') or {}
        if not isinstance(metadata, dict) or metadata.get('continue'):
            return None
        return data['items']

    def namespaces():
        items = query(['get', 'namespaces', '--chunk-size=100', '-o', 'json'])
        if items is None or not items or len(items) > 200:
            return None
        names = []
        for item in items:
            meta = item.get('metadata') if isinstance(item, dict) else None
            name = meta.get('name') if isinstance(meta, dict) else None
            if not isinstance(name, str) or not name:
                return None
            names.append(name)
        return sorted(set(names)) if len(set(names)) == len(names) else None

    names = namespaces()
    if names is None:
        return {'success': False, 'error': 'Unable to list all namespaces for drain preview, or namespace count exceeds 200; drain is blocked.', 'affected_pods': None, 'scope_complete': False}
    affected = []
    for namespace in names:
        items = query(['get', 'pods', '-n', namespace, '--field-selector', f'spec.nodeName={node_name}', '--chunk-size=100', '-o', 'json'])
        if items is None:
            return {'success': False, 'error': f'Unable to inspect pods in namespace {namespace}; drain is blocked.', 'affected_pods': None, 'scope_complete': False}
        for pod in items:
            meta = pod.get('metadata') if isinstance(pod, dict) else None
            spec = pod.get('spec') if isinstance(pod, dict) else None
            if not isinstance(meta, dict) or not meta.get('name') or meta.get('namespace') != namespace or not isinstance(spec, dict) or spec.get('nodeName') != node_name:
                return {'success': False, 'error': f'Unexpected pod data in namespace {namespace}; drain is blocked.', 'affected_pods': None, 'scope_complete': False}
            affected.append(f"{namespace}/{meta['name']}")
    if namespaces() != names:
        return {'success': False, 'error': 'Namespace list changed or could not be rechecked; drain is blocked. Retry the preview.', 'affected_pods': None, 'scope_complete': False}
    return {'success': True, 'affected_pods': sorted(affected), 'scope_complete': True, 'namespaces_checked': len(names),
            'warning': 'This is a point-in-time snapshot, not a lock. DaemonSet pods are listed but normally not evicted; other pods can change before drain.'}


def _node_operation(params: Dict[str, str], operation: str) -> Dict[str, Any]:
    """Node scheduling operations via kubectl cce plugin (no EIP needed).

    Uses kubectl-cce to connect through the CCE API Gateway with AK/SK credentials.
    Requires kubectl + kubectl-cce plugin (install via huawei-cloud-kubectl-cce-installer skill).
    """
    region = params["region"]
    cluster_id = params["cluster_id"]
    node_name = params["node_name"]
    confirm = params.get("confirm", "").lower() == "true"

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    inspection = None
    if operation == 'drain':
        inspection = _inspect_node_pods(ctx, region, cluster_id, node_name)
        if not inspection.get('success'):
            return {**inspection, 'operation': operation, 'node': node_name, 'requires_confirmation': False}

    # cordon/uncordon/drain: check confirm BEFORE making API calls
    if operation in ("cordon", "uncordon", "drain") and not confirm:
        result = {"success": False, "requires_confirmation": True, "operation": operation,
                  "node": node_name, "hint": "Add confirm=true to confirm"}
        if inspection:
            result.update({k: v for k, v in inspection.items() if k != 'success'})
        return result

    try:
        if operation == "status":
            resp = kubectl_cce(ctx, region, cluster_id, [
                "get", "node", node_name, "-o", "json",
            ])
            if not resp["success"]:
                return resp
            node = resp["data"]
            unschedulable = node.get("spec", {}).get("unschedulable", False)
            conditions = {c["type"]: c["status"] for c in node.get("status", {}).get("conditions", [])}
            return {
                "success": True, "operation": "status", "node": node_name,
                "schedulable": not unschedulable,
                "ready": conditions.get("Ready") == "True",
                "conditions": conditions,
            }

        elif operation == "cordon":
            resp = kubectl_cce(ctx, region, cluster_id, ["cordon", node_name])
            if not resp["success"]:
                return resp
            return {"success": True, "operation": "cordon", "node": node_name, "message": "Node cordoned"}

        elif operation == "uncordon":
            resp = kubectl_cce(ctx, region, cluster_id, ["uncordon", node_name])
            if not resp["success"]:
                return resp
            return {"success": True, "operation": "uncordon", "node": node_name, "message": "Node uncordoned"}

        elif operation == "drain":
            # kubectl drain handles cordon + eviction + PDB + DaemonSet skip natively
            resp = kubectl_cce(ctx, region, cluster_id, [
                "drain", node_name,
                "--ignore-daemonsets",
                "--delete-emptydir-data",
                "--grace-period=30",
                "--timeout=120s",
            ], timeout=150)
            if not resp["success"]:
                # Check if it's a PDB-related error
                err = resp.get("error", "")
                if "PodDisruptionBudget" in err or "PDB" in err:
                    return {
                        "success": False, "operation": "drain", "node": node_name,
                        "error": err,
                        "warning": "Drain blocked by PodDisruptionBudget. Inspect workload availability and the PDB before planning further action.",
                        "hint": "Drain may have cordoned the node or evicted pods. Check node scheduling and pod state before retrying.",
                    }
                return {**resp, 'hint': 'Drain may have cordoned the node or evicted pods. Check node scheduling and pod state before retrying.'}
            return {
                "success": True, "operation": "drain", "node": node_name,
                "message": f"Node {node_name} drained successfully (cordoned + evicted all evictable pods)",
            }

        else:
            return {"success": False, "error": f"Unknown operation: {operation}"}

    except Exception as e:
        return {"success": False, "error": str(e), "error_type": type(e).__name__}


def cce_node_cordon(params: Dict[str, str]) -> Dict[str, Any]:
    return _node_operation(params, "cordon")

def cce_node_uncordon(params: Dict[str, str]) -> Dict[str, Any]:
    return _node_operation(params, "uncordon")

def cce_node_drain(params: Dict[str, str]) -> Dict[str, Any]:
    return _node_operation(params, "drain")

def cce_node_status(params: Dict[str, str]) -> Dict[str, Any]:
    return _node_operation(params, "status")


# ============================================================
# Nodepool: create (SDK), resize/delete (name->UID)
# ============================================================

def create_node_pool(params: Dict[str, str]) -> Dict[str, Any]:
    """Create node pool via SDK (hcloud defect). Uses resolve_node_login."""
    region = params["region"]
    cluster_id = params["cluster_id"]
    nodepool_name = params["nodepool_name"]
    flavor = params["flavor"]
    availability_zone = params["availability_zone"]
    root_volume_size = int(params["root_volume_size"])
    root_volume_type = params["root_volume_type"]
    initial_node_count = int(params.get("initial_node_count", 1))
    os_type = params.get("os_type", "Huawei Cloud EulerOS 2.0")
    ssh_key = params.get("ssh_key")
    password = params.get("password")
    data_volumes = json.loads(params["data_volumes"]) if params.get("data_volumes") else None
    subnet_id = params.get("subnet_id")
    autoscaling_enabled = params.get("autoscaling_enabled", "false").lower() == "true"
    min_node_count = int(params.get("min_node_count", 0)) if autoscaling_enabled else None
    max_node_count = int(params.get("max_node_count", 0)) if autoscaling_enabled else None

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}
    if not ctx.project_id:
        return {"success": False, "error": "Unable to resolve project_id; provide the correct project_id explicitly"}

    login_config, was_auto = resolve_node_login(ssh_key, password)

    try:
        from huaweicloudsdkcce.v3 import (
            CreateNodePoolRequest, NodePool, NodePoolMetadata, NodePoolSpec,
            NodeSpec, Volume, Login, UserPassword, NodeNicSpec, NodePoolNodeAutoscaling,
        )

        client = create_cce_client(region, ctx.ak, ctx.sk, ctx.project_id, ctx.security_token)

        # Build login from resolve_node_login output
        login = Login()
        if "sshKey" in login_config:
            login.ssh_key = login_config["sshKey"]
        elif "userPassword" in login_config:
            login.user_password = UserPassword(
                username=login_config["userPassword"]["username"],
                password=login_config["userPassword"]["password"],
            )

        root_volume = Volume(size=root_volume_size, volumetype=root_volume_type)
        node_spec = NodeSpec(flavor=flavor, az=availability_zone, os=os_type,
                             root_volume=root_volume, login=login)
        if data_volumes:
            node_spec.data_volumes = [
                Volume(size=dv.get("size", 100), volumetype=dv.get("type", "SSD")) for dv in data_volumes
            ]
        if subnet_id:
            node_spec.node_nic_spec = NodeNicSpec(primary_nic={"subnetId": subnet_id})

        spec = NodePoolSpec(initial_node_count=initial_node_count, node_template=node_spec)
        if autoscaling_enabled:
            spec.autoscaling = NodePoolNodeAutoscaling(
                enable=True, min_node_count=min_node_count, max_node_count=max_node_count,
            )

        body = NodePool(kind="NodePool", api_version="v3",
                        metadata=NodePoolMetadata(name=nodepool_name), spec=spec)
        request = CreateNodePoolRequest(cluster_id=cluster_id)
        request.body = body
        response = client.create_node_pool(request)

        msg = f"Node pool '{nodepool_name}' creation submitted"
        if was_auto:
            msg += ". Node login password was auto-generated. To access nodes, reset the password via CCE console or ECS API."
        metadata = getattr(response, 'metadata', None)
        nodepool_id = metadata.get('uid') if isinstance(metadata, dict) else getattr(metadata, 'uid', None)
        return {
            "success": True, "region": region, "cluster_id": cluster_id,
            "action": "create_node_pool", "nodepool_name": nodepool_name, "nodepool_id": nodepool_id, "message": msg,
        }
    except Exception as e:
        return {"success": False, "error": str(e), "error_type": type(e).__name__}


def resize_node_pool(params: Dict[str, str]) -> Dict[str, Any]:
    """Resize node pool. name->UID resolution via ListNodePools, then ScaleNodePool."""
    region = params["region"]
    cluster_id = params["cluster_id"]
    nodepool_id = params["nodepool_id"]  # could be name or UID
    try:
        node_count = int(params["node_count"])
        if node_count < 0:
            raise ValueError("node_count must be a non-negative integer")
    except (TypeError, ValueError):
        return {"success": False, "error": "node_count must be a non-negative integer"}
    confirm = params.get("confirm", "").lower() == "true"

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    if not confirm:
        return {"success": False, "requires_confirmation": True, "operation": "resize_nodepool",
                "nodepool_id": nodepool_id, "target_node_count": node_count,
                "hint": "Add confirm=true to confirm"}

    # Resolve name->UID
    list_result = run(ctx, region, "CCE", "ListNodePools", {"cluster_id": cluster_id})
    if not list_result["success"]:
        return list_result

    items = list_result["data"].get("items")
    if not isinstance(items, list):
        return {"success": False, "error": "CCE ListNodePools returned an unexpected response"}
    matches = [pool for pool in items if nodepool_id in ((pool.get("metadata") or {}).get("uid"), (pool.get("metadata") or {}).get("name"))]
    if len(matches) != 1 or not (matches[0].get("metadata") or {}).get("uid"):
        return {"success": False, "error": "nodepool_id must match exactly one node pool in the target cluster"}
    pool = matches[0]
    uid = pool["metadata"]["uid"]
    if params.get("expected_node_count") is not None:
        try:
            expected = int(params["expected_node_count"])
            status = pool.get("status") or {}
            current = status.get("currentNode", status.get("currentNodeCount", status.get("current_node_count")))
            if expected < 0 or isinstance(current, bool) or not isinstance(current, int) or current < 0:
                raise ValueError("Cannot verify the current node count; re-run the preview")
            if current != expected:
                raise ValueError("Node count changed since preview; obtain a new preview and confirmation")
            if any(status.get(key) not in (None, 0) for key in ("creatingNode", "deletingNode")):
                raise ValueError("Node pool is changing; obtain a new preview after it stabilizes")
        except (TypeError, ValueError) as exc:
            return {"success": False, "error": str(exc)}

    result = run(ctx, region, "CCE", "ScaleNodePool", {
        "cluster_id": cluster_id, "nodepool_id": uid,
        "apiVersion": "v3", "kind": "NodePool",
        "spec.desiredNodeCount": str(node_count),
        "spec.scaleGroups.1": "default",
    })
    if not result["success"]:
        return result
    return {
        "success": True, "region": region, "cluster_id": cluster_id,
        "action": "resize_node_pool", "nodepool_id": nodepool_id,
        "target_node_count": node_count, "message": "Node pool resize submitted",
    }


def delete_node_pool(params: Dict[str, str]) -> Dict[str, Any]:
    """Delete node pool. name->UID resolution, then DeleteNodePool."""
    region = params["region"]
    cluster_id = params["cluster_id"]
    nodepool_id = params["nodepool_id"]
    confirm = params.get("confirm", "").lower() == "true"

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    if not confirm:
        return {"success": False, "requires_confirmation": True, "operation": "delete_node_pool",
                "nodepool_id": nodepool_id,
                "hint": "Add confirm=true to confirm"}

    # Resolve name->UID
    list_result = run(ctx, region, "CCE", "ListNodePools", {"cluster_id": cluster_id})
    if not list_result["success"]:
        return list_result

    items = list_result["data"].get("items")
    if not isinstance(items, list):
        return {"success": False, "error": "CCE ListNodePools returned an unexpected response"}
    matches = [pool for pool in items if nodepool_id in ((pool.get("metadata") or {}).get("uid"), (pool.get("metadata") or {}).get("name"))]
    if len(matches) != 1 or not (matches[0].get("metadata") or {}).get("uid"):
        return {"success": False, "error": "nodepool_id must match exactly one node pool in the target cluster"}
    uid = matches[0]["metadata"]["uid"]

    result = run(ctx, region, "CCE", "DeleteNodePool", {
        "cluster_id": cluster_id, "nodepool_id": uid,
    })
    if not result["success"]:
        return result
    return {
        "success": True, "region": region, "cluster_id": cluster_id,
        "action": "delete_node_pool", "nodepool_id": nodepool_id,
        "message": "Node pool deletion submitted",
    }


# ============================================================
# Addon: install/update (hcloud --param=value)
# ============================================================

def install_cce_addon(params: Dict[str, str]) -> Dict[str, Any]:
    """Install addon via hcloud --cli-jsonInput (annotation keys contain '/')."""
    region = params["region"]
    cluster_id = params["cluster_id"]
    addon_template_name = params["addon_template_name"]
    addon_version = params.get("addon_version")
    values = json.loads(params["values"]) if params.get("values") else {}

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    body = {
        "kind": "Addon",
        "apiVersion": "v3",
        "metadata": {"annotations": {"addon.install/type": "install"}},
        "spec": {
            "clusterID": cluster_id,
            "addonTemplateName": addon_template_name,
        },
    }
    if addon_version:
        body["spec"]["version"] = addon_version
    if values:
        body["spec"]["values"] = values

    result = run_with_body(ctx, region, "CCE", "CreateAddonInstance", body)
    if not result["success"]:
        return result
    return {
        "success": True, "region": region, "cluster_id": cluster_id,
        "action": "install_cce_addon",
        "addon_template_name": addon_template_name,
        "message": f"Addon {addon_template_name} installation submitted",
    }


def update_cce_addon(params: Dict[str, str]) -> Dict[str, Any]:
    """Update addon via hcloud --cli-jsonInput (annotation keys contain '/')."""
    region = params["region"]
    cluster_id = params["cluster_id"]
    addon_id = params["addon_id"]
    addon_template_name = params.get("addon_template_name")
    addon_version = params.get("addon_version")
    values = json.loads(params["values"]) if params.get("values") else {}

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}

    body = {
        "kind": "Addon",
        "apiVersion": "v3",
        "metadata": {"annotations": {"addon.upgrade/type": "upgrade"}},
        "spec": {
            "clusterID": cluster_id,
        },
    }
    if addon_template_name:
        body["spec"]["addonTemplateName"] = addon_template_name
    if addon_version:
        body["spec"]["version"] = addon_version
    if values:
        body["spec"]["values"] = values

    result = run_with_body(ctx, region, "CCE", "UpdateAddonInstance", body,
                           path_params={"id": addon_id})
    if not result["success"]:
        return result
    return {
        "success": True, "region": region, "cluster_id": cluster_id,
        "action": "update_cce_addon", "addon_id": addon_id,
        "message": f"Addon {addon_id} update submitted",
    }
