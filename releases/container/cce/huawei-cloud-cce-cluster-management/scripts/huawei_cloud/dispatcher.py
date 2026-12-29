"""CLI dispatch for CCE cluster management skill.

Data-driven architecture: 14 simple tools defined as a mapping table,
12 special tools routed to special_ops functions. No per-tool Python wrappers.
"""

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, Optional

from .hcloud_runner import resolve_cce_cluster_id, resolve_credentials, run
from . import confirmation, preflight, special_ops


# ============================================================
# Simple tools: data-driven, no Python function per tool
# Format: tool_name -> (service, operation, required_params, confirm_required)
# ============================================================

SIMPLE_TOOLS = {
    # VPC
    "huawei_list_vpc":         ("VPC", "ListVpcs",   ("region",), False),
    "huawei_list_vpc_subnets": ("VPC", "ListSubnets", ("region",), False),

    # EIP
    "huawei_list_eips":        ("EIP", "ListPublicips",  ("region",), False),
    "huawei_delete_eip":       ("EIP", "DeletePublicip", ("region", "publicip_id"), True),

    # Cluster (query + lifecycle, excluding create/bind which need special logic)
    "huawei_list_cce_clusters":      ("CCE", "ListClusters",                ("region",), False),
    "huawei_delete_cce_cluster":     ("CCE", "DeleteCluster",              ("region", "cluster_id"), True),
    "huawei_hibernate_cce_cluster":  ("CCE", "HibernateCluster",           ("region", "cluster_id"), True),
    "huawei_awake_cce_cluster":      ("CCE", "AwakeCluster",               ("region", "cluster_id"), False),

    # Node (query + delete, excluding create + kubectl ops)
    "huawei_list_cce_nodes":    ("CCE", "ListNodes",   ("region", "cluster_id"), False),
    "huawei_delete_cce_node":   ("CCE", "DeleteNode",  ("region", "cluster_id", "node_id"), True),
    "huawei_get_cce_nodes":     ("CCE", "ListNodes",   ("region", "cluster_id"), False),

    # Nodepool (list only, excluding create/resize/delete which need name->UID)
    "huawei_list_cce_nodepools": ("CCE", "ListNodePools", ("region", "cluster_id"), False),

    # Addon (query + delete, excluding install/update which need special logic)
    "huawei_list_cce_addons":       ("CCE", "ListAddonInstances",  ("region", "cluster_id"), False),
    "huawei_get_cce_addon_detail":  ("CCE", "ShowAddonInstance",   ("region", "cluster_id", "addon_id"), False),
    "huawei_uninstall_cce_addon":   ("CCE", "DeleteAddonInstance", ("region", "cluster_id", "addon_id"), True),
}


# ============================================================
# Special tools: routed to special_ops functions
# Format: tool_name -> (handler, required_params)
# ============================================================

SPECIAL_TOOLS = {
    # Read-only task preparation
    "huawei_prepare_cce_cluster": (preflight.prepare_cluster, ("region",)),
    "huawei_prepare_cce_nodepool": (preflight.prepare_nodepool, ("region", "cluster_id")),
    "huawei_prepare_cce_nodepool_resize": (preflight.prepare_nodepool_resize, ("region", "cluster_id")),
    # Cluster: create (hybrid SDK), bind/unbind EIP, kubeconfig
    "huawei_create_cce_cluster":    (special_ops.create_cce_cluster,    ("region", "cluster_name", "vpc_id", "subnet_id")),
    "huawei_get_cce_cluster_status": (special_ops.get_cce_cluster_status, ("region", "cluster_id")),
    "huawei_bind_cce_cluster_eip":  (special_ops.bind_cce_cluster_eip,  ("region", "cluster_id", "eip_id")),
    "huawei_unbind_cce_cluster_eip": (special_ops.unbind_cce_cluster_eip, ("region", "cluster_id")),
    "huawei_get_cce_kubeconfig":     (special_ops.get_cce_kubeconfig,    ("region", "cluster_id")),

    # Node: create (resolve_node_login), kubectl ops
    "huawei_create_cce_node":       (special_ops.create_cce_node,       ("region", "cluster_id", "flavor", "availability_zone", "root_volume_size", "root_volume_type")),
    "huawei_cce_node_cordon":       (special_ops.cce_node_cordon,       ("region", "cluster_id", "node_name")),
    "huawei_cce_node_uncordon":     (special_ops.cce_node_uncordon,     ("region", "cluster_id", "node_name")),
    "huawei_cce_node_drain":        (special_ops.cce_node_drain,        ("region", "cluster_id", "node_name")),
    "huawei_cce_node_status":       (special_ops.cce_node_status,       ("region", "cluster_id", "node_name")),

    # Nodepool: create (SDK), resize/delete (name->UID)
    "huawei_create_cce_nodepool":   (special_ops.create_node_pool,      ("region", "cluster_id", "nodepool_name", "flavor", "availability_zone", "root_volume_size", "root_volume_type")),
    "huawei_add_cce_nodepool_scale_group": (special_ops.add_nodepool_scale_group, ("region", "cluster_id", "nodepool_id", "scale_group_name", "flavor")),
    "huawei_update_cce_nodepool": (special_ops.update_node_pool, ("region", "cluster_id", "nodepool_id")),
    "huawei_update_cce_nodepool_scale_group": (special_ops.update_nodepool_scale_group, ("region", "cluster_id", "nodepool_id", "scale_group_id")),
    "huawei_delete_cce_nodepool_scale_group": (special_ops.delete_nodepool_scale_group, ("region", "cluster_id", "nodepool_id", "scale_group_id")),
    "huawei_resize_cce_nodepool":   (special_ops.resize_node_pool,      ("region", "cluster_id", "nodepool_id", "node_count")),
    "huawei_delete_cce_nodepool":   (special_ops.delete_node_pool,      ("region", "cluster_id", "nodepool_id")),

    # Addon: install/update (hcloud --param=value)
    "huawei_install_cce_addon":     (special_ops.install_cce_addon,     ("region", "cluster_id", "addon_template_name")),
    "huawei_update_cce_addon":      (special_ops.update_cce_addon,      ("region", "cluster_id", "addon_id", "addon_template_name")),
}


# Params that are internal (not passed to hcloud)
_INTERNAL_PARAMS = {"region", "ak", "sk", "confirm", "_action"}

# User-facing param names that need renaming for hcloud
_PARAM_RENAME = {"addon_id": "id"}


def _check_required(params: Dict[str, str], required: tuple) -> Optional[str]:
    """Return error message if required params are missing, else None."""
    missing = [k for k in required if not params.get(k)]
    if missing:
        return f"{', '.join(missing)} are required" if len(missing) > 1 else f"{missing[0]} is required"
    return None


def _handle_simple(params: Dict[str, str], service: str, operation: str,
                   required: tuple, confirm_required: bool) -> Dict[str, Any]:
    """Generic handler for simple hcloud tools."""
    region = params.get("region")
    if not region:
        return {"success": False, "error": "region is required"}

    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided. Set HW_ACCESS_KEY and HW_SECRET_KEY."}

    if confirm_required and params.get("confirm", "").lower() != "true":
        return {
            "success": False,
            "requires_confirmation": True,
            "error": "Confirmation required. Add confirm=true to proceed.",
            "hint": f"Add confirm=true parameter to confirm this operation.",
        }

    # Build hcloud params (exclude internal params, rename mapped params)
    hcloud_params = {}
    for k, v in params.items():
        if k in _INTERNAL_PARAMS or v is None:
            continue
        hcloud_name = _PARAM_RENAME.get(k, k)
        hcloud_params[hcloud_name] = v
    # Always include project_id from resolved credentials (needed for path-based APIs)
    if ctx.project_id:
        hcloud_params.setdefault("project_id", ctx.project_id)

    result = run(ctx, region, service, operation, hcloud_params)
    if result.get("success"):
        result["action"] = params.get("_action", "")
        result["region"] = region
    return result


def is_registered_action(action: str) -> bool:
    """Check if an action name is registered."""
    return action in SIMPLE_TOOLS or action in SPECIAL_TOOLS


def _create_cluster_guarded(params: Dict[str, str]) -> Dict[str, Any]:
    allowed = {"region", "project_id", "ak", "sk", "_action", "confirmation_token", "confirm", "cluster_name", "vpc_id", "subnet_id", "eni_subnet_id", "cluster_type", "container_network_type", "flavor_id", "cluster_version", "availability_zone", "container_network_cidr", "service_network_cidr", "description", "wait_seconds", "poll_interval_seconds"}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {"success": False, "error": "Unsupported creation parameters: " + ", ".join(unknown)}
    try:
        wait = int(params.get("wait_seconds", "0"))
        interval = int(params.get("poll_interval_seconds", "15"))
        if not 0 <= wait <= 900 or not 1 <= interval <= 60:
            raise ValueError("wait_seconds must be 0-900 and poll_interval_seconds must be 1-60")
    except (ValueError, TypeError) as exc:
        return {"success": False, "error": str(exc)}
    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), params["region"])
    if not ctx.ak or not ctx.sk:
        return {"success": False, "error": "Credentials not provided."}
    if not ctx.project_id:
        return {"success": False, "error": "Unable to resolve project_id; provide the correct project_id explicitly"}
    preview = preflight.prepare_cluster(params)
    if not preview.get("success"):
        return preview
    if not preview.get("parameters_complete"):
        preview["requires_confirmation"] = False
        preview["status"] = "needs_input"
        return preview
    token = params.get("confirmation_token")
    network = preview.get("network") or {}
    binding = {**params, "_effective_parameters": preview.get("parameters"), "_effective_checks": preview.get("checks"), "_effective_network": {key: network.get(key) for key in ("node_subnet_id", "pod_eni_subnet_id", "pod_subnet_fallback", "eip")}}
    try:
        if not token:
            return {"success": False, "requires_confirmation": True, "status": "preview", "risk_level": "R1", "preview": preview,
                    "confirmation_token": confirmation.issue("huawei_create_cce_cluster", binding, ctx), "expires_in_seconds": confirmation.TTL_SECONDS,
                    "message": "Review the network, unchecked items and potential charges; execute only after user confirmation."}
        confirmation.consume(token, "huawei_create_cce_cluster", binding, ctx)
    except (OSError, ValueError) as exc:
        return {"success": False, "error": str(exc)}
    result = special_ops.create_cce_cluster(params)
    if not result.get("success"):
        diagnostic = str(result.get("error", "Cluster creation failed"))
        for secret in (ctx.ak, ctx.sk, ctx.security_token):
            if secret:
                diagnostic = diagnostic.replace(secret, "***")
        result["error"] = diagnostic
        result["status"] = "unknown"
        result["hint"] = "Inspect CCE clusters and jobs before retrying; a request may have reached the service."
        return result
    result["status"] = "accepted"
    if wait and result.get("cluster_id"):
        state = special_ops.get_cce_cluster_status({**params, "cluster_id": result["cluster_id"]})
        result["status"] = state.get("status", "unknown")
        result["cluster_state"] = state
        if not state.get("success"):
            result["success"] = False
            result["hint"] = "The creation request was accepted; query the cluster ID before retrying."
    return result


def _create_nodepool_guarded(params: Dict[str, str]) -> Dict[str, Any]:
    allowed = {'region', 'cluster_id', 'project_id', 'ak', 'sk', '_action', 'confirmation_token', 'nodepool_name', 'flavor', 'availability_zone', 'root_volume_size', 'root_volume_type', 'initial_node_count', 'os_type', 'data_volumes', 'allow_no_data_volumes', 'subnet_id', 'ssh_key', 'password', 'autoscaling_enabled', 'min_node_count', 'max_node_count'}
    unknown = sorted(set(params) - allowed)
    if unknown:
        hint = ' Use initial_node_count for the number of nodes created with a new node pool.' if 'node_count' in unknown else ''
        return {'success': False, 'error': 'Unsupported node-pool creation parameters: ' + ', '.join(unknown) + '.' + hint}
    if params.get('ssh_key') and params.get('password'):
        return {'success': False, 'error': 'Provide only one of ssh_key or password'}
    ctx = resolve_credentials(params.get('ak'), params.get('sk'), params.get('project_id'), params['region'])
    if not ctx.ak or not ctx.sk or not ctx.project_id:
        return {'success': False, 'error': 'Valid AK/SK and a resolved project_id are required'}
    preview = preflight.prepare_nodepool(params)
    if not preview.get('success'):
        return preview
    if not preview.get('ready'):
        return {**preview, 'status': 'needs_input', 'requires_confirmation': False}
    pools = run(ctx, params['region'], 'CCE', 'ListNodePools', {'cluster_id': params['cluster_id']})
    if not pools.get('success'):
        return pools
    items = (pools.get('data') or {}).get('items')
    if not isinstance(items, list):
        return {'success': False, 'error': 'CCE ListNodePools returned an unexpected response; cannot check duplicate names'}
    if any((item.get('metadata') or {}).get('name') == params['nodepool_name'] for item in items if isinstance(item, dict)):
        return {'success': False, 'error': 'A node pool with this exact name already exists; inspect it before retrying'}
    env_password = os.environ.get('CCE_NODE_PASSWORD') if not params.get('ssh_key') and not params.get('password') else None
    login_source = 'ssh_key' if params.get('ssh_key') else 'password' if params.get('password') else 'environment_password' if env_password else 'generated_password'
    binding = {**params, '_effective_parameters': preview.get('parameters'), '_cluster': preview.get('cluster'), '_login_source': login_source,
               '_environment_password_digest': hashlib.sha256(env_password.encode()).hexdigest() if env_password else None}
    try:
        token = params.get('confirmation_token')
        if not token:
            return {'success': False, 'requires_confirmation': True, 'status': 'preview', 'risk_level': 'R1', 'preview': preview,
                    'login_source': login_source, 'confirmation_token': confirmation.issue('huawei_create_cce_nodepool', binding, ctx),
                    'expires_in_seconds': confirmation.TTL_SECONDS,
                    'message': 'Review the node count, disk, networking, login method and potential charges; execute only after user confirmation.'}
        confirmation.consume(token, 'huawei_create_cce_nodepool', binding, ctx)
    except (OSError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}
    try:
        result = special_ops.create_node_pool(params)
    except Exception as exc:
        result = {'success': False, 'error': str(exc), 'error_type': type(exc).__name__}
    if not result.get('success'):
        diagnostic = str(result.get('error', 'Node-pool creation failed'))
        for secret in (ctx.ak, ctx.sk, ctx.security_token, params.get('password'), env_password):
            if secret:
                diagnostic = diagnostic.replace(secret, '***')
        result['error'] = diagnostic
        result['status'] = 'unknown'
        result['hint'] = 'Inspect the node pool and jobs before retrying; a request may have reached CCE.'
        return result
    return {**result, 'status': 'accepted', 'hint': 'Creation was submitted; query the node pool and nodes for completion.'}


def _create_node_guarded(params: Dict[str, str]) -> Dict[str, Any]:
    allowed = {'region', 'cluster_id', 'project_id', 'ak', 'sk', '_action', 'confirmation_token', 'flavor', 'availability_zone', 'root_volume_size', 'root_volume_type', 'node_count', 'os_type', 'data_volumes', 'allow_no_data_volumes', 'subnet_id', 'ssh_key', 'password'}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {'success': False, 'error': 'Unsupported node creation parameters: ' + ', '.join(unknown)}
    if params.get('ssh_key') and params.get('password'):
        return {'success': False, 'error': 'Provide only one of ssh_key or password'}
    ctx = resolve_credentials(params.get('ak'), params.get('sk'), params.get('project_id'), params['region'])
    if not ctx.ak or not ctx.sk or not ctx.project_id:
        return {'success': False, 'error': 'Valid AK/SK and a resolved project_id are required'}
    try:
        preview = preflight.prepare_node(params)
    except (ValueError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}
    if not preview.get('success'):
        return preview
    if not preview.get('ready'):
        return {**preview, 'status': 'needs_input', 'requires_confirmation': False}
    env_password = os.environ.get('CCE_NODE_PASSWORD') if not params.get('ssh_key') and not params.get('password') else None
    login_source = 'ssh_key' if params.get('ssh_key') else 'password' if params.get('password') else 'environment_password' if env_password else 'generated_password'
    binding = {**params, '_effective_parameters': preview.get('parameters'), '_cluster': preview.get('cluster'), '_login_source': login_source,
               '_environment_password_digest': hashlib.sha256(env_password.encode()).hexdigest() if env_password else None}
    try:
        if not params.get('confirmation_token'):
            return {'success': False, 'requires_confirmation': True, 'status': 'preview', 'risk_level': 'R1', 'preview': preview,
                    'login_source': login_source, 'confirmation_token': confirmation.issue('huawei_create_cce_node', binding, ctx),
                    'expires_in_seconds': confirmation.TTL_SECONDS,
                    'message': 'Review the node count, disk, networking, login method and potential charges; execute only after user confirmation.'}
        confirmation.consume(params['confirmation_token'], 'huawei_create_cce_node', binding, ctx)
    except (OSError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}
    try:
        result = special_ops.create_cce_node(params)
    except Exception as exc:
        result = {'success': False, 'error': str(exc), 'error_type': type(exc).__name__}
    if not result.get('success'):
        diagnostic = str(result.get('error', 'Node creation failed'))
        for secret in (ctx.ak, ctx.sk, ctx.security_token, params.get('password'), env_password):
            if secret:
                diagnostic = diagnostic.replace(secret, '***')
        result['error'] = diagnostic
        result['status'] = 'unknown'
        result['hint'] = 'Inspect cluster nodes and jobs before retrying; a request may have reached CCE.'
        return result
    return {**result, 'status': 'accepted', 'hint': 'Creation was submitted; query cluster nodes and jobs for completion.'}


def _resize_nodepool_guarded(params: Dict[str, str]) -> Dict[str, Any]:
    allowed = {'region', 'cluster_id', 'project_id', 'ak', 'sk', '_action', 'confirmation_token', 'nodepool_id', 'node_count', 'expected_node_count'}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {'success': False, 'error': 'Unsupported resize parameters: ' + ', '.join(unknown) + '; request a new preview and use confirmation_token.'}
    ctx = resolve_credentials(params.get('ak'), params.get('sk'), params.get('project_id'), params['region'])
    if not ctx.ak or not ctx.sk or not ctx.project_id:
        return {'success': False, 'error': 'Valid AK/SK and a resolved project_id are required'}
    preview = preflight.prepare_nodepool_resize(params)
    if not preview.get('success') or not preview.get('ready'):
        return preview
    values = preview['parameters']
    if params.get('expected_node_count') is not None:
        try:
            expected = preflight._nonnegative(params['expected_node_count'], 'expected_node_count')
            if expected != values['current_node_count']:
                return {'success': False, 'error': 'Node count changed; request a new preview and confirmation'}
        except (TypeError, ValueError) as exc:
            return {'success': False, 'error': str(exc)}
    binding = {**params, '_effective_parameters': values}
    try:
        if not params.get('confirmation_token'):
            return {'success': False, 'requires_confirmation': True, 'status': 'preview', 'risk_level': 'R1', 'preview': preview,
                    'confirmation_token': confirmation.issue('huawei_resize_cce_nodepool', binding, ctx), 'expires_in_seconds': confirmation.TTL_SECONDS,
                    'message': 'Review the current count, target, costs and workload impact; execute only after user confirmation.'}
        confirmation.consume(params['confirmation_token'], 'huawei_resize_cce_nodepool', binding, ctx)
    except (OSError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}
    result = special_ops.resize_node_pool({**params, 'nodepool_id': values['nodepool_id'], 'node_count': str(values['node_count']),
                                           'expected_node_count': str(values['current_node_count']), 'confirm': 'true'})
    if not result.get('success'):
        return {**result, 'status': 'unknown', 'hint': 'Inspect the node pool and jobs before retrying; a request may have reached CCE.'}
    return {**result, 'status': 'accepted', 'hint': 'Resize was submitted; query the node pool and nodes for completion.'}


def _bind_eip_guarded(params: Dict[str, str]) -> Dict[str, Any]:
    allowed = {'region', 'cluster_id', 'project_id', 'ak', 'sk', '_action', 'eip_id', 'confirmation_token'}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {'success': False, 'error': 'Unsupported EIP binding parameters: ' + ', '.join(unknown)}
    ctx = resolve_credentials(params.get('ak'), params.get('sk'), params.get('project_id'), params['region'])
    if not ctx.ak or not ctx.sk or not ctx.project_id:
        return {'success': False, 'error': 'Valid AK/SK and a resolved project_id are required'}
    eip_result = run(ctx, params['region'], 'EIP', 'ShowPublicip/v2', {'publicip_id': params['eip_id']})
    if not eip_result.get('success'):
        return eip_result
    eip = (eip_result.get('data') or {}).get('publicip')
    if not isinstance(eip, dict) or eip.get('id') != params['eip_id']:
        return {'success': False, 'error': 'The specified EIP could not be verified'}
    if eip.get('port_id') or eip.get('associate_instance_id'):
        return {'success': False, 'error': 'The selected EIP is already associated with a resource'}
    if 'port_id' not in eip and 'associate_instance_id' not in eip:
        return {'success': False, 'error': 'EIP association state is unavailable; refusing to bind'}
    cluster_result = run(ctx, params['region'], 'CCE', 'ShowCluster', {'cluster_id': params['cluster_id']})
    if not cluster_result.get('success'):
        return cluster_result
    cluster_data = cluster_result.get('data') or {}
    status = cluster_data.get('status') if isinstance(cluster_data, dict) else None
    if not isinstance(status, dict) or not isinstance(status.get('endpoints'), list):
        return {'success': False, 'error': 'Cluster endpoints are unavailable; refusing to bind'}
    external = [item for item in status['endpoints'] if isinstance(item, dict) and item.get('type') == 'External']
    if external:
        return {'success': False, 'error': 'The cluster already has an external endpoint; review it before binding another EIP'}
    observed = {key: eip.get(key) for key in ('id', 'status', 'public_ip_address', 'port_id', 'associate_instance_id', 'updated_at')}
    binding = {**params, '_observed_eip': observed, '_cluster_endpoints': status['endpoints']}
    try:
        if not params.get('confirmation_token'):
            return {'success': False, 'status': 'preview', 'risk_level': 'R1', 'requires_confirmation': True,
                    'preview': {'cluster_id': params['cluster_id'], 'eip': observed,
                                'warning': 'Binding exposes the cluster endpoint to the configured network and may incur charges.'},
                    'confirmation_token': confirmation.issue('huawei_bind_cce_cluster_eip', binding, ctx),
                    'expires_in_seconds': confirmation.TTL_SECONDS}
        confirmation.consume(params['confirmation_token'], 'huawei_bind_cce_cluster_eip', binding, ctx)
    except (OSError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}
    result = special_ops.bind_cce_cluster_eip(params)
    if not result.get('success'):
        return {**result, 'status': 'unknown', 'hint': 'Inspect the cluster endpoint and EIP before retrying.'}
    return {**result, 'status': 'accepted', 'hint': 'Verify the cluster endpoint and EIP association after the request.'}


def _addon_guarded(params: Dict[str, str], action: str) -> Dict[str, Any]:
    allowed = {'region', 'cluster_id', 'project_id', 'ak', 'sk', '_action', 'addon_id', 'addon_template_name', 'addon_version', 'values', 'confirmation_token', 'wait_seconds', 'poll_interval_seconds'}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {'success': False, 'error': 'Unsupported add-on parameters: ' + ', '.join(unknown)}
    try:
        values = json.loads(params['values']) if 'values' in params else {}
        if not isinstance(values, dict):
            raise ValueError('values must be a JSON object')
    except (ValueError, TypeError):
        return {'success': False, 'error': 'values must be a valid JSON object'}
    try:
        wait = int(params.get('wait_seconds', '0'))
        interval = int(params.get('poll_interval_seconds', '10'))
        if not 0 <= wait <= 600 or not 1 <= interval <= 60:
            raise ValueError
    except (ValueError, TypeError):
        return {'success': False, 'error': 'wait_seconds must be 0-600 and poll_interval_seconds must be 1-60'}
    if action == 'huawei_update_cce_addon' and not params.get('addon_version'):
        return {'success': False, 'error': 'addon_version is required to update an add-on'}
    ctx = resolve_credentials(params.get('ak'), params.get('sk'), params.get('project_id'), params['region'])
    if not ctx.ak or not ctx.sk or not ctx.project_id:
        return {'success': False, 'error': 'Valid AK/SK and a resolved project_id are required'}
    if params.get('addon_version'):
        templates = run(ctx, params['region'], 'CCE', 'ListAddonTemplates', {'addon_template_name': params['addon_template_name']})
        if not templates.get('success'):
            return {'success': False, 'error': 'Unable to verify add-on template versions; check permissions and connectivity'}
        data = templates.get('data') or {}
        items = data.get('items') if isinstance(data, dict) else None
        if not isinstance(items, list):
            return {'success': False, 'error': 'Add-on template list returned an unexpected response'}
        matches = [item for item in items if isinstance(item, dict) and isinstance(item.get('metadata'), dict) and item['metadata'].get('name') == params['addon_template_name']]
        if len(matches) != 1:
            return {'success': False, 'error': 'Add-on template name was not found or is ambiguous'}
        spec = matches[0].get('spec')
        versions = spec.get('versions') if isinstance(spec, dict) else None
        if not isinstance(versions, list):
            return {'success': False, 'error': 'Add-on template versions are unavailable'}
        if not any(isinstance(item, dict) and item.get('version') == params['addon_version'] for item in versions):
            return {'success': False, 'error': 'Requested add-on version is not available in the selected region and template'}
    listed = run(ctx, params['region'], 'CCE', 'ListAddonInstances', {'cluster_id': params['cluster_id']})
    if not listed.get('success'):
        return listed
    data = listed.get('data') or {}
    items = data.get('items') if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {'success': False, 'error': 'Add-on list returned an unexpected response; cannot verify current add-ons'}
    instances = []
    for item in items:
        if not isinstance(item, dict):
            return {'success': False, 'error': 'Add-on list returned an unexpected item'}
        meta = item.get('metadata') or {}
        spec = item.get('spec') or {}
        status = item.get('status') or {}
        if not all(isinstance(part, dict) for part in (meta, spec, status)):
            return {'success': False, 'error': 'Add-on list returned an unexpected item'}
        instances.append({'id': meta.get('uid'), 'name': meta.get('name'), 'template': spec.get('addonTemplateName'),
                          'version': spec.get('version'), 'status': status.get('status')})
    instances.sort(key=lambda item: (str(item.get('id') or ''), str(item.get('name') or '')))
    target = None
    if action == 'huawei_update_cce_addon':
        matches = [item for item in instances if item.get('id') == params['addon_id']]
        if len(matches) != 1:
            return {'success': False, 'error': 'addon_id must match exactly one add-on instance in the target cluster'}
        target = matches[0]
        if target.get('template') and target['template'] != params['addon_template_name']:
            return {'success': False, 'error': 'addon_template_name does not match the selected add-on instance'}
    binding = {**params, '_observed_addons': instances}
    try:
        if not params.get('confirmation_token'):
            return {'success': False, 'status': 'preview', 'risk_level': 'R1', 'requires_confirmation': True,
                    'preview': {'cluster_id': params['cluster_id'], 'action': action, 'addon_template_name': params['addon_template_name'],
                                'addon_id': params.get('addon_id'), 'addon_version': params.get('addon_version'), 'current_instance': target,
                                'existing_instances': instances, 'values_provided': 'values' in params,
                                'warning': 'Review values securely; cluster compatibility, required values, cost and impact are not verified.',
                                'wait_seconds': wait},
                    'confirmation_token': confirmation.issue(action, binding, ctx), 'expires_in_seconds': confirmation.TTL_SECONDS}
        confirmation.consume(params['confirmation_token'], action, binding, ctx)
    except (OSError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}
    handler = special_ops.install_cce_addon if action == 'huawei_install_cce_addon' else special_ops.update_cce_addon
    try:
        result = handler(params)
    except Exception as exc:
        return {'success': False, 'status': 'unknown', 'error': 'Add-on request failed', 'error_type': type(exc).__name__,
                'hint': 'Inspect the add-on list and jobs before retrying; the request may have reached CCE.'}
    if not result.get('success'):
        data = result.get('data') if isinstance(result.get('data'), dict) else {}
        code = data.get('error_code')
        code = code if isinstance(code, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', code) else None
        diagnostic = ' '.join(str(value) for value in (result.get('error'), code) if value).lower()
        if any(term in diagnostic for term in ('forbidden', 'permission', 'unauthorized', 'access denied')):
            category = 'permission'
        elif any(term in diagnostic for term in ('timeout', 'timed out', 'connection', 'unreachable')):
            category = 'network'
        elif any(term in diagnostic for term in ('invalid parameter', 'invalid request', 'bad request')):
            category = 'invalid_request'
        else:
            category = 'unknown'
        return {'success': False, 'status': 'unknown', 'error': 'Add-on request failed; inspect the add-on list and jobs before retrying.',
                'error_code': code, 'error_category': category,
                'hint': 'Check the error code, permissions, version compatibility and connectivity; the request may have reached CCE.'}
    if wait:
        deadline = time.monotonic() + wait
        previous_ids = {item['id'] for item in instances}
        while True:
            current = run(ctx, params['region'], 'CCE', 'ListAddonInstances', {'cluster_id': params['cluster_id']})
            data = current.get('data') or {}
            items = data.get('items') if isinstance(data, dict) else None
            if not current.get('success') or not isinstance(items, list):
                return {**result, 'status': 'unknown', 'hint': 'Request accepted but status query failed; inspect the add-on before retrying.'}
            matches = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                meta, spec = item.get('metadata') or {}, item.get('spec') or {}
                if not isinstance(meta, dict) or not isinstance(spec, dict):
                    continue
                if (action == 'huawei_update_cce_addon' and meta.get('uid') == params['addon_id']) or (action == 'huawei_install_cce_addon' and meta.get('uid') and meta.get('uid') not in previous_ids and spec.get('addonTemplateName') == params['addon_template_name']):
                    matches.append(item)
            if len(matches) > 1:
                return {**result, 'status': 'unknown', 'hint': 'Multiple matching add-ons found; inspect them before retrying.'}
            if matches:
                item = matches[0]
                status_data = item.get('status')
                state = status_data.get('status', '') if isinstance(status_data, dict) else ''
                version = (item.get('spec') or {}).get('version')
                expected = params.get('addon_version')
                if state in ('running', 'available') and (not expected or version == expected):
                    return {**result, 'status': 'running', 'addon_id': item['metadata'].get('uid'), 'addon_version': version}
                if state in ('abnormal', 'failed', 'error'):
                    return {**result, 'success': False, 'status': 'failed', 'addon_status': state, 'hint': 'Inspect add-on details and jobs for the failure reason.'}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {**result, 'status': 'timeout', 'hint': 'Request accepted but final add-on status is not yet confirmed; inspect before retrying.'}
            time.sleep(min(interval, remaining))
    return {**result, 'status': 'accepted', 'hint': 'Query the add-on instance and wait for its actual status.'}


def _unbind_eip_guarded(params: Dict[str, str]) -> Dict[str, Any]:
    allowed = {'region', 'cluster_id', 'project_id', 'ak', 'sk', '_action', 'confirmation_token'}
    unknown = sorted(set(params) - allowed)
    if unknown:
        return {'success': False, 'error': 'Unsupported EIP unbinding parameters: ' + ', '.join(unknown)}
    ctx = resolve_credentials(params.get('ak'), params.get('sk'), params.get('project_id'), params['region'])
    if not ctx.ak or not ctx.sk or not ctx.project_id:
        return {'success': False, 'error': 'Valid AK/SK and a resolved project_id are required'}
    cluster = run(ctx, params['region'], 'CCE', 'ShowCluster', {'cluster_id': params['cluster_id']})
    if not cluster.get('success'):
        return cluster
    data = cluster.get('data') or {}
    status = data.get('status') if isinstance(data, dict) else None
    if not isinstance(status, dict) or not isinstance(status.get('endpoints'), list):
        return {'success': False, 'error': 'Cluster endpoints are unavailable; refusing to unbind'}
    external = [item for item in status['endpoints'] if isinstance(item, dict) and item.get('type') == 'External']
    if not external:
        return {'success': False, 'error': 'No external endpoint was found; verify cluster EIP state before unbinding'}
    binding = {**params, '_external_endpoints': external}
    try:
        if not params.get('confirmation_token'):
            return {'success': False, 'status': 'preview', 'risk_level': 'R1', 'requires_confirmation': True,
                    'preview': {'cluster_id': params['cluster_id'], 'external_endpoints': external,
                                'warning': 'Unbinding may interrupt public access to the cluster API.'},
                    'confirmation_token': confirmation.issue('huawei_unbind_cce_cluster_eip', binding, ctx),
                    'expires_in_seconds': confirmation.TTL_SECONDS}
        confirmation.consume(params['confirmation_token'], 'huawei_unbind_cce_cluster_eip', binding, ctx)
    except (OSError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}
    result = special_ops.unbind_cce_cluster_eip(params)
    if not result.get('success'):
        return {**result, 'status': 'unknown', 'hint': 'Inspect the cluster endpoint before retrying.'}
    return {**result, 'status': 'accepted', 'hint': 'Verify the cluster endpoint after the request.'}


def dispatch_action(action: str, params: Dict[str, str]) -> Dict[str, Any]:
    """Dispatch an action to the appropriate handler."""
    params = dict(params)  # copy to avoid mutation
    params["_action"] = action
    if "region" not in params:
        region = os.environ.get("HW_REGION_NAME")
        if region:
            params["region"] = region

    creation_required = {
        'huawei_create_cce_cluster': ('region', 'cluster_name', 'vpc_id', 'subnet_id', 'flavor_id'),
        'huawei_create_cce_nodepool': ('region', 'cluster_id', 'nodepool_name', 'flavor', 'availability_zone', 'root_volume_size', 'root_volume_type'),
        'huawei_create_cce_node': ('region', 'cluster_id', 'flavor', 'availability_zone', 'root_volume_size', 'root_volume_type'),
        'huawei_resize_cce_nodepool': ('region', 'cluster_id', 'nodepool_id', 'node_count'),
        'huawei_bind_cce_cluster_eip': ('region', 'cluster_id', 'eip_id'),
        'huawei_install_cce_addon': ('region', 'cluster_id', 'addon_template_name'),
        'huawei_update_cce_addon': ('region', 'cluster_id', 'addon_id', 'addon_template_name'),
    }
    if action in creation_required:
        missing = [key for key in creation_required[action] if not params.get(key)]
        if action == 'huawei_create_cce_nodepool' and str(params.get('autoscaling_enabled', '')).lower() == 'true':
            missing.extend(key for key in ('min_node_count', 'max_node_count') if not params.get(key))
        if missing:
            output = {'success': False, 'status': 'needs_input', 'error': 'Missing required parameters: ' + ', '.join(missing),
                      'missing_parameters': missing, 'requires_confirmation': False}
            if action == 'huawei_resize_cce_nodepool' and any(key in params for key in ('add_count', 'remove_count')):
                output['hint'] = 'Use add_count or remove_count with huawei_prepare_cce_nodepool_resize, then pass its desired total as node_count.'
            if action == 'huawei_bind_cce_cluster_eip' and 'eip_id' in missing:
                output['hint'] = 'Use huawei_list_eips to show existing EIPs and ask the user to select one; this tool never creates or selects an EIP.'
            return output
        if action == 'huawei_resize_cce_nodepool' and any(key in params for key in ('add_count', 'remove_count')):
            return {'success': False, 'error': 'Use add_count or remove_count only with huawei_prepare_cce_nodepool_resize; pass its desired total as node_count to huawei_resize_cce_nodepool.'}

    resolution = None
    if params.get("cluster_id"):
        region = params.get("region")
        if not region:
            return {"success": False, "error": "region is required"}
        ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), region)
        if not ctx.ak or not ctx.sk:
            return {"success": False, "error": "Credentials not provided. Set HW_ACCESS_KEY and HW_SECRET_KEY."}
        input_cluster_id = params["cluster_id"]
        resolution = resolve_cce_cluster_id(ctx, region, input_cluster_id)
        if not resolution.get("success"):
            return resolution
        params["cluster_id"] = resolution["id"]

    if action in SIMPLE_TOOLS:
        service, operation, required, confirm_required = SIMPLE_TOOLS[action]
        error = _check_required(params, required)
        if error:
            return {"success": False, "error": error}
        result = _handle_simple(params, service, operation, required, confirm_required)
    elif action in SPECIAL_TOOLS:
        handler, required = SPECIAL_TOOLS[action]
        error = _check_required(params, required)
        if error:
            return {"success": False, "error": error}
        guarded = {'huawei_create_cce_cluster': _create_cluster_guarded, 'huawei_create_cce_nodepool': _create_nodepool_guarded,
                   'huawei_create_cce_node': _create_node_guarded, 'huawei_resize_cce_nodepool': _resize_nodepool_guarded,
                   'huawei_bind_cce_cluster_eip': _bind_eip_guarded, 'huawei_unbind_cce_cluster_eip': _unbind_eip_guarded}
        result = _addon_guarded(params, action) if action in ('huawei_install_cce_addon', 'huawei_update_cce_addon') else guarded.get(action, handler)(params)
    else:
        return {"success": False, "error": f"Unknown action: {action}"}

    if resolution and resolution.get("resolved_from_name") and result.get("success"):
        result["resolved_resource_ids"] = [{"parameter": "cluster_id", "input": input_cluster_id, "resolved_id": resolution["id"]}]
    return result
