import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
from huawei_cloud import cce_availability_risk as scanner, kubectl_cce, cce_auto_inspection, cce_inspection, cce_diagnosis


def test_gateway_paginates_and_never_uses_all_namespaces():
    pages = [{'metadata': {'continue': 'next token'}, 'items': [{'metadata': {'name': 'one'}}]},
             {'metadata': {}, 'items': [{'metadata': {'name': 'two'}}]}]
    with patch.object(kubectl_cce, 'run', side_effect=pages) as execute:
        rows = kubectl_cce._get('region', 'cluster', 'ak', 'sk', 'project', 'pods', 'default')
    assert len(rows) == 2
    args = execute.call_args.args[5]
    assert '--raw' in args and 'continue=next+token' in args[-1]
    assert '-A' not in args and '--all-namespaces' not in args


def test_gateway_propagates_project_and_credentials_without_command_line_secrets():
    response = subprocess.CompletedProcess([], 0, json.dumps({'items': []}), '')
    with patch.object(kubectl_cce, 'get_credentials_with_region', return_value=('ak', 'sk', 'project')), patch.object(kubectl_cce.subprocess, 'run', return_value=response) as execute:
        result = kubectl_cce.get_nodes('region', 'cluster', 'ak', 'sk', 'project')
    assert result['success']
    command = execute.call_args.args[0]
    assert '--project-id' in command and 'project' in command and '--cce-insecure-upstream-tls=true' in command
    assert 'ak' not in command and 'sk' not in command


def test_inventory_failure_is_a_gap_not_a_healthy_inventory():
    with patch.object(scanner.kubectl_cce, 'get_resources', side_effect=ValueError('permission denied')):
        inventory, gaps = scanner._collect_k8s_inventory('region', 'cluster', 'ak', 'sk', 'project', 100)
    assert inventory == {} and any('permission denied' in gap for gap in gaps)


def test_invalid_kubernetes_list_is_not_silently_empty():
    with patch.object(kubectl_cce, 'run', return_value={'error': 'invalid'}):
        result = kubectl_cce.get_nodes('region', 'cluster')
    assert not result['success'] and 'invalid Kubernetes list' in result['error']


def test_inspection_imports_gateway_helpers_without_dispatcher_initialization():
    assert cce_inspection.get_kubernetes_pods is kubectl_cce.get_pods
    assert cce_inspection.get_kubernetes_events is kubectl_cce.get_events
    assert cce_auto_inspection.get_kubernetes_deployments is kubectl_cce.get_deployments
    assert cce_diagnosis.get_kubernetes_services is kubectl_cce.get_services


def test_cluster_name_requires_unique_match_and_show_verification():
    uid = '6169abe9-ef37-11f1-a4cc-0255ac100266'
    item = SimpleNamespace(metadata=SimpleNamespace(name='example', uid=uid))
    client = SimpleNamespace(list_clusters=lambda _: SimpleNamespace(items=[item]), show_cluster=lambda _: item)
    with patch.object(kubectl_cce, 'get_credentials_with_region', return_value=('ak', 'sk', 'project')), patch.object(kubectl_cce, 'create_cce_client', return_value=client):
        assert kubectl_cce.resolve_cluster('region', 'example', 'ak', 'sk', 'project') == uid
        client.list_clusters = lambda _: SimpleNamespace(items=[item, item])
        try:
            kubectl_cce.resolve_cluster('region', 'example', 'ak', 'sk', 'project')
        except ValueError as exc:
            assert 'correct region and cluster ID' in str(exc)
        else:
            raise AssertionError('ambiguous cluster must fail')
