from types import SimpleNamespace
from unittest.mock import patch

import pytest

from huawei_cloud import special_ops

CTX = SimpleNamespace(ak='ak', sk='sk', security_token=None, project_id='project')
BASE = {'region': 'r', 'cluster_id': 'cluster', 'nodepool_id': 'pool'}
LIST = {'success': True, 'data': {'items': [{'metadata': {'uid': 'pool-id', 'name': 'pool'}}]}}
POOL = {'success': True, 'data': {'metadata': {'uid': 'pool-id', 'name': 'pool', 'resourceVersion': 10}, 'spec': {'initialNodeCount': 2, 'autoscaling': {'enable': True, 'minNodeCount': 1, 'maxNodeCount': 5}, 'nodeTemplate': {'k8sTags': {'old': 'label'}, 'taints': []}, 'extensionScaleGroups': [{'metadata': {'uid': 'id-a', 'name': 'group-a'}, 'spec': {'flavor': 'old', 'az': 'az1', 'autoscaling': {'enable': False}}}, {'metadata': {'uid': 'id-b', 'name': 'group-b'}, 'spec': {'flavor': 'other', 'az': 'az2'}}]}}}


def execute_update(tmp_path, monkeypatch, handler, params):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL, LIST, POOL, POOL]), patch.object(special_ops, 'run_with_body', return_value={'success': True}) as call:
        preview = handler(params)
        assert preview['requires_confirmation'] and not call.called
        result = handler({**params, 'confirmation_token': preview['confirmation_token']})
    assert result['success']
    assert result['verification']['status'] == 'observed'
    return preview, call.call_args.args[4]


def test_update_pool_autoscaling_and_name_preserves_count(tmp_path, monkeypatch):
    preview, body = execute_update(tmp_path, monkeypatch, special_ops.update_node_pool, {**BASE, 'new_name': 'new-pool', 'max_node_count': '8'})
    assert preview['preview']['before']['autoscaling']['maxNodeCount'] == 5
    assert body['metadata']['name'] == 'new-pool'
    assert body['spec'] == {'ignoreInitialNodeCount': True, 'autoscaling': {'enable': True, 'minNodeCount': 1, 'maxNodeCount': 8}}


def test_accepted_update_with_failed_recheck_is_not_reported_verified(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**BASE, 'new_name': 'new-pool'}
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL, LIST, POOL, {'success': False, 'error': 'query failed'}]), patch.object(special_ops, 'run_with_body', return_value={'success': True}):
        preview = special_ops.update_node_pool(params)
        result = special_ops.update_node_pool({**params, 'confirmation_token': preview['confirmation_token']})
    assert result['success'] and result['status'] == 'accepted'
    assert result['verification']['status'] == 'unavailable'


@pytest.mark.parametrize('args', [{'min_node_count': '9'}, {'autoscaling_enabled': 'perhaps'}, {'initialNodeCount': '0'}, {'labels': '{}'}, {'taints': '[]', 'taint_sync_policy': 'invalid'}])
def test_invalid_pool_updates_stop(args):
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL]), patch.object(special_ops, 'run_with_body') as update:
        result = special_ops.update_node_pool({**BASE, **args})
    assert not result['success'] and not update.called


def test_update_labels_and_taints_requires_explicit_sync(tmp_path, monkeypatch):
    params = {**BASE, 'labels': '{"team":"ops"}', 'label_sync_policy': 'ignore', 'taints': '[{"key":"dedicated","value":"batch","effect":"NoSchedule"}]', 'taint_sync_policy': 'refresh'}
    preview, body = execute_update(tmp_path, monkeypatch, special_ops.update_node_pool, params)
    assert preview['preview']['before']['labels'] == {'old': 'label'}
    assert body['spec']['nodeTemplate']['k8sTags'] == {'team': 'ops'}
    assert body['spec']['taintPolicyOnExistingNodes'] == 'refresh'


@pytest.mark.parametrize('delete', [False, True])
def test_group_updates_preserve_other_uid_and_count(tmp_path, monkeypatch, delete):
    handler = special_ops.delete_nodepool_scale_group if delete else special_ops.update_nodepool_scale_group
    params = {**BASE, 'scale_group_id': 'group-a'}
    if not delete:
        params['autoscaling_priority'] = '2'
    preview, body = execute_update(tmp_path, monkeypatch, handler, params)
    groups = body['spec']['extensionScaleGroups']
    assert body['spec']['ignoreInitialNodeCount'] is True
    assert 'initialNodeCount' not in body['spec']
    assert next(g for g in groups if g['metadata']['uid'] == 'id-b')['spec']['flavor'] == 'other'
    if delete:
        assert preview['risk_level'] == 'R0' and len(groups) == 1
    else:
        assert next(g for g in groups if g['metadata']['uid'] == 'id-a')['spec']['autoscaling']['extensionPriority'] == 2


def test_changed_pool_prevents_update(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    changed = {'success': True, 'data': {**POOL['data'], 'metadata': {**POOL['data']['metadata'], 'resourceVersion': 11}}}
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL, LIST, changed]), patch.object(special_ops, 'run_with_body') as update:
        preview = special_ops.update_node_pool({**BASE, 'new_name': 'new-pool'})
        result = special_ops.update_node_pool({**BASE, 'new_name': 'new-pool', 'confirmation_token': preview['confirmation_token']})
    assert not result['success'] and not update.called


def test_unknown_or_default_group_is_rejected():
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL]), patch.object(special_ops, 'run_with_body') as update:
        result = special_ops.delete_nodepool_scale_group({**BASE, 'scale_group_id': 'default'})
    assert not result['success'] and not update.called


def test_extension_autoscaling_update_preserves_identity(tmp_path, monkeypatch):
    params = {**BASE, 'scale_group_id': 'group-a', 'autoscaling_enabled': 'true', 'min_node_count': '1', 'max_node_count': '4'}
    preview, body = execute_update(tmp_path, monkeypatch, special_ops.update_nodepool_scale_group, params)
    group = body['spec']['extensionScaleGroups'][0]
    assert group['metadata']['uid'] == 'id-a'
    assert group['spec']['autoscaling'] == {'enable': True, 'minNodeCount': 1, 'maxNodeCount': 4}
    assert preview['preview']['after']['spec']['autoscaling']['enable'] is True


def test_extension_autoscaling_rejects_zero_minimum():
    params = {**BASE, 'scale_group_id': 'group-a', 'autoscaling_enabled': 'true', 'min_node_count': '0', 'max_node_count': '4'}
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL]), patch.object(special_ops, 'run_with_body') as update:
        result = special_ops.update_nodepool_scale_group(params)
    assert not result['success'] and not update.called


@pytest.mark.parametrize('change', [{'flavor': 'new'}, {'availability_zone': 'other-az'}])
def test_extension_spec_change_fails_closed(change):
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL]), patch.object(special_ops, 'run_with_body') as update:
        result = special_ops.update_nodepool_scale_group({**BASE, 'scale_group_id': 'group-a', **change})
    assert not result['success'] and 'not supported' in result['error'] and not update.called
