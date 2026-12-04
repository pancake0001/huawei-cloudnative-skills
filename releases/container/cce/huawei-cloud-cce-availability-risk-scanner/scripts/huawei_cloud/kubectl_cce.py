"""Bounded Kubernetes access through the CCE plugin, without kubeconfig or EIP."""
import json
import os
import re
import subprocess
import uuid
from urllib.parse import quote, urlencode

from .common import get_credentials_with_region, create_cce_client


def resolve_cluster(region, cluster_id, ak=None, sk=None, project_id=None):
    if not region or not cluster_id:
        raise ValueError('region and cluster_id are required')
    access, secret, project = get_credentials_with_region(region, ak, sk, project_id)
    if not access or not secret or not project:
        raise ValueError('Unable to resolve credentials or project_id; provide valid region and cluster ID')
    from huaweicloudsdkcce.v3 import ListClustersRequest, ShowClusterRequest
    try:
        client = create_cce_client(region, access, secret, project)
        try:
            normalized = str(uuid.UUID(cluster_id))
        except (ValueError, TypeError, AttributeError):
            matches = [item.metadata.uid for item in (client.list_clusters(ListClustersRequest()).items or [])
                       if item.metadata and item.metadata.name == cluster_id]
            if len(matches) != 1:
                raise ValueError('Cluster name has no unique exact match')
            normalized = str(uuid.UUID(matches[0]))
        result = client.show_cluster(ShowClusterRequest(cluster_id=normalized))
        if not result.metadata or result.metadata.uid != normalized:
            raise ValueError('Cluster ID validation failed')
        return normalized
    except Exception as exc:
        raise ValueError('Unable to verify CCE cluster; provide the correct region and cluster ID') from exc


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


def _get(region, cluster_id, ak, sk, project_id, resource, namespace=None, labels=None):
    paths = {'nodes': '/api/v1/nodes', 'namespaces': '/api/v1/namespaces'}
    scoped = {'deployments': ('apps/v1', 'deployments'), 'replicasets': ('apps/v1', 'replicasets'),
              'statefulsets': ('apps/v1', 'statefulsets'), 'daemonsets': ('apps/v1', 'daemonsets'),
              'hpa': ('autoscaling/v2', 'horizontalpodautoscalers'), 'pdb': ('policy/v1', 'poddisruptionbudgets'),
              'ingresses': ('networking.k8s.io/v1', 'ingresses'), 'pods': (None, 'pods'),
              'services': (None, 'services'), 'events': (None, 'events')}
    if resource in scoped:
        if not namespace:
            raise ValueError('namespace is required for workload queries')
        group, name = scoped[resource]
        prefix = '/apis/' + group if group else '/api/v1'
        path = '{}/namespaces/{}/{}'.format(prefix, quote(namespace, safe=''), name)
    else:
        path = paths[resource]
    items, continuation = [], None
    seen = set()
    while True:
        params = {'limit': 200}
        if labels:
            params['labelSelector'] = labels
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


def get_resources(region, cluster_id, ak, sk, project_id, resource, namespace=None, labels=None):
    if resource in ('nodes', 'namespaces'):
        return _get(region, cluster_id, ak, sk, project_id, resource)
    items = []
    for ns in _namespaces(region, cluster_id, ak, sk, project_id, namespace):
        items.extend(_get(region, cluster_id, ak, sk, project_id, resource, ns, labels))
    return items


def get_pods(region, cluster_id, ak=None, sk=None, project_id=None, namespace=None, labels=None):
    try:
        pods = []
        for item in get_resources(region, cluster_id, ak, sk, project_id, 'pods', namespace, labels):
            meta, spec, status = item.get('metadata', {}), item.get('spec', {}), item.get('status', {})
            statuses = status.get('containerStatuses') or []
            state_reason = next(((s.get('state', {}).get('waiting') or {}).get('reason') for s in statuses if s.get('state', {}).get('waiting')), None)
            pods.append({'name': meta.get('name'), 'namespace': meta.get('namespace'), 'status': status.get('phase'),
                         'phase': status.get('phase'), 'reason': status.get('reason'), 'message': status.get('message'),
                         'node': spec.get('nodeName'), 'ip': status.get('podIP'), 'host_ip': status.get('hostIP'),
                         'labels': meta.get('labels', {}), 'owner_references': _snake(meta.get('ownerReferences', [])),
                         'conditions': _snake(status.get('conditions', [])), 'containers': _snake(spec.get('containers', [])),
                         'container_statuses': _snake(statuses), 'state_reason': state_reason})
        return {'success': True, 'count': len(pods), 'pods': pods}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}


def get_events(region, cluster_id, ak=None, sk=None, project_id=None, namespace=None, limit=500):
    try:
        rows = get_resources(region, cluster_id, ak, sk, project_id, 'events', namespace)
        events = [{'name': x.get('metadata', {}).get('name'), 'namespace': x.get('metadata', {}).get('namespace'),
                   'type': x.get('type'), 'reason': x.get('reason'), 'message': x.get('message'),
                   'count': x.get('count'), 'last_timestamp': x.get('lastTimestamp'),
                   'involved_object': _snake(x.get('involvedObject', {}))} for x in rows]
        return {'success': True, 'count': len(events), 'events': events[:limit], 'truncated': len(events) > limit}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}


def get_services(region, cluster_id, ak=None, sk=None, project_id=None, namespace=None):
    try:
        rows = get_resources(region, cluster_id, ak, sk, project_id, 'services', namespace)
        services = []
        for item in rows:
            m, spec, status = item.get('metadata', {}), item.get('spec', {}), item.get('status', {})
            addresses = (status.get('loadBalancer') or {}).get('ingress') or []
            services.append({'name': m.get('name'), 'namespace': m.get('namespace'), 'type': spec.get('type'),
                             'annotations': m.get('annotations', {}), 'selector': spec.get('selector', {}),
                             'cluster_ip': spec.get('clusterIP'), 'load_balancer_ip': addresses[0].get('ip') if addresses else None,
                             'ports': spec.get('ports', [])})
        return {'success': True, 'count': len(services), 'services': services}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}


def get_ingresses(region, cluster_id, ak=None, sk=None, project_id=None, namespace=None):
    try:
        rows = get_resources(region, cluster_id, ak, sk, project_id, 'ingresses', namespace)
        ingresses = [{'name': x.get('metadata', {}).get('name'), 'namespace': x.get('metadata', {}).get('namespace'),
                      'labels': x.get('metadata', {}).get('labels', {}), 'annotations': x.get('metadata', {}).get('annotations', {}),
                      'ingress_class_name': x.get('spec', {}).get('ingressClassName'), 'rules': _snake(x.get('spec', {}).get('rules', [])),
                      'tls': _snake(x.get('spec', {}).get('tls', []))} for x in rows]
        return {'success': True, 'count': len(ingresses), 'ingresses': ingresses}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}


def get_namespaces(region, cluster_id, ak=None, sk=None, project_id=None):
    try:
        rows = get_resources(region, cluster_id, ak, sk, project_id, 'namespaces')
        namespaces = [{'name': x.get('metadata', {}).get('name'), 'status': x.get('status', {}).get('phase'),
                       'labels': x.get('metadata', {}).get('labels', {})} for x in rows]
        return {'success': True, 'count': len(namespaces), 'namespaces': namespaces}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}


def get_workloads(region, cluster_id, namespace=None, limit=100, include_data=False, ak=None, sk=None, project_id=None, resource='statefulsets'):
    try:
        rows = get_resources(region, cluster_id, ak, sk, project_id, resource, namespace)
        result = []
        for item in rows[:limit]:
            m, spec, status = item.get('metadata', {}), item.get('spec', {}), item.get('status', {})
            ds = resource == 'daemonsets'
            info = {'name': m.get('name'), 'namespace': m.get('namespace'), 'created': m.get('creationTimestamp'),
                    'desired_replicas': status.get('desiredNumberScheduled', 0) if ds else spec.get('replicas', 1),
                    'current_replicas': status.get('currentNumberScheduled' if ds else 'currentReplicas', 0),
                    'ready_replicas': status.get('numberReady' if ds else 'readyReplicas', 0),
                    'available_replicas': status.get('numberAvailable' if ds else 'availableReplicas', 0),
                    'updated_replicas': status.get('updatedNumberScheduled' if ds else 'updatedReplicas', 0),
                    'images': [c.get('image') for c in spec.get('template', {}).get('spec', {}).get('containers', [])]}
            if include_data:
                info['spec'] = _snake(spec)
            result.append(info)
        return {'success': True, 'count': len(result), resource: result, 'truncated': len(rows) > limit}
    except (ValueError, KeyError, TypeError) as exc:
        return {'success': False, 'error': str(exc)}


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
