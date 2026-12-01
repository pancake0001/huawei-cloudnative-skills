"""Bounded Kubernetes access through the CCE plugin, without kubeconfig or EIP."""
import json
import os
import re
import subprocess
from urllib.parse import quote, urlencode

from .common import get_credentials_with_region


def _snake(value):
    if isinstance(value, list):
        return [_snake(item) for item in value]
    if isinstance(value, dict):
        return {re.sub(r'(?<!^)(?=[A-Z])', '_', key).lower(): _snake(item) for key, item in value.items()}
    return value


def run(region, cluster_id, ak, sk, project_id, args, document=None):
    access, secret, project = get_credentials_with_region(region, ak, sk, project_id)
    if not region or not cluster_id or not project:
        raise ValueError('region, cluster_id and a resolvable project_id are required')
    if not access or not secret:
        raise ValueError('AK and SK are required for kubectl cce')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('HW_', 'HUAWEI_', 'HUAWEICLOUD_', 'OS_', 'CCE_'))}
    env['HW_ACCESS_KEY'], env['HW_SECRET_KEY'] = access, secret
    # Only use an environment token alongside its associated environment credentials.
    if ((not ak and not sk) or (access == (os.environ.get('HW_ACCESS_KEY') or os.environ.get('HUAWEI_AK')) and secret == (os.environ.get('HW_SECRET_KEY') or os.environ.get('HUAWEI_SK')))):
        token = os.environ.get('HW_SECURITY_TOKEN') or os.environ.get('HUAWEI_SECURITY_TOKEN')
        if token:
            env['HW_SECURITY_TOKEN'] = token
    cmd = ['kubectl', 'cce', '--cce-insecure-upstream-tls=true', '--cluster-id', cluster_id, '--region', region, '--project-id', project] + args
    try:
        result = subprocess.run(cmd, input=json.dumps(document) if document is not None else None,
                                capture_output=True, text=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('kubectl cce failed or timed out: ' + type(exc).__name__) from exc
    if result.returncode:
        message = (result.stderr or result.stdout or 'kubectl cce failed')[:2000]
        for sensitive in (access, secret, env.get('HW_SECURITY_TOKEN')):
            if sensitive:
                message = message.replace(sensitive, '***')
        raise ValueError(message)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError('kubectl cce returned non-JSON output') from exc


def _get(region, cluster_id, ak, sk, project_id, resource, namespace=None):
    paths = {'nodes': '/api/v1/nodes', 'namespaces': '/api/v1/namespaces'}
    if resource in ('deployments', 'hpa'):
        if not namespace:
            raise ValueError('namespace is required for workload queries')
        group = 'apps/v1' if resource == 'deployments' else 'autoscaling/v2'
        name = 'deployments' if resource == 'deployments' else 'horizontalpodautoscalers'
        path = '/apis/{}/namespaces/{}/{}'.format(group, quote(namespace, safe=''), name)
    else:
        path = paths[resource]
    items, continuation = [], None
    seen = set()
    while True:
        params = {'limit': 200}
        if continuation:
            params['continue'] = continuation
        result = run(region, cluster_id, ak, sk, project_id, ['get', '--raw', path + '?' + urlencode(params)])
        if not isinstance(result, dict) or not isinstance(result.get('items'), list):
            raise ValueError('kubectl cce returned an invalid Kubernetes list')
        items.extend(result['items'])
        continuation = (result.get('metadata') or {}).get('continue')
        if not continuation:
            return items
        if continuation in seen:
            raise ValueError('Kubernetes pagination returned a repeated continuation token')
        seen.add(continuation)


def _namespaces(region, cluster_id, ak, sk, project_id, namespace):
    if namespace:
        return [namespace]
    return [item['metadata']['name'] for item in _get(region, cluster_id, ak, sk, project_id, 'namespaces')]


def get_nodes(region, cluster_id, ak=None, sk=None, project_id=None):
    try:
        nodes = []
        for item in _get(region, cluster_id, ak, sk, project_id, 'nodes'):
            meta, status = item.get('metadata', {}), item.get('status', {})
            info = status.get('nodeInfo', {})
            ready = next((c.get('status') for c in status.get('conditions', []) if c.get('type') == 'Ready'), 'Unknown')
            nodes.append({'name': meta.get('name'), 'ready': ready, 'status': ready,
                          'cpu': status.get('capacity', {}).get('cpu'), 'memory': status.get('capacity', {}).get('memory'),
                          'allocatable_cpu': status.get('allocatable', {}).get('cpu'), 'allocatable_memory': status.get('allocatable', {}).get('memory'),
                          'kubelet_version': info.get('kubeletVersion'), 'os': info.get('osImage'), 'container_runtime': info.get('containerRuntimeVersion')})
        return {'success': True, 'count': len(nodes), 'nodes': nodes}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}


def get_deployments(region, cluster_id, ak=None, sk=None, project_id=None, namespace=None):
    try:
        deployments = []
        for ns in _namespaces(region, cluster_id, ak, sk, project_id, namespace):
            for item in _get(region, cluster_id, ak, sk, project_id, 'deployments', ns):
                meta, spec, status = item.get('metadata', {}), item.get('spec', {}), item.get('status', {})
                deployments.append({'name': meta.get('name'), 'namespace': meta.get('namespace', ns), 'labels': meta.get('labels', {}),
                                    'created': meta.get('creationTimestamp'), 'replicas': status.get('replicas'),
                                    'ready_replicas': status.get('readyReplicas'), 'available_replicas': status.get('availableReplicas'),
                                    'desired_replicas': spec.get('replicas'), 'strategy': spec.get('strategy', {}).get('type')})
        return {'success': True, 'count': len(deployments), 'deployments': deployments}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}


def get_hpas(region, cluster_id, ak=None, sk=None, project_id=None, namespace=None, include_system=False):
    try:
        hpas = []
        for ns in _namespaces(region, cluster_id, ak, sk, project_id, namespace):
            if ns == 'kube-system' and not include_system:
                continue
            for item in _get(region, cluster_id, ak, sk, project_id, 'hpa', ns):
                meta, spec, status = item.get('metadata', {}), item.get('spec', {}), item.get('status', {})
                hpas.append({'name': meta.get('name'), 'namespace': meta.get('namespace', ns), 'created': meta.get('creationTimestamp'),
                             'labels': meta.get('labels', {}), 'annotations': meta.get('annotations', {}),
                             'scale_target_ref': _snake(spec.get('scaleTargetRef', {})), 'min_replicas': spec.get('minReplicas'),
                             'max_replicas': spec.get('maxReplicas'), 'metrics': _snake(spec.get('metrics', [])),
                             'current_replicas': status.get('currentReplicas'), 'desired_replicas': status.get('desiredReplicas'),
                             'current_metrics': _snake(status.get('currentMetrics', [])), 'conditions': _snake(status.get('conditions', []))})
        return {'success': True, 'count': len(hpas), 'hpas': hpas}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}
