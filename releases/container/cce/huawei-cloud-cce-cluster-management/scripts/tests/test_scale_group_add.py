from types import SimpleNamespace
from unittest.mock import patch

from huawei_cloud import special_ops


CTX = SimpleNamespace(ak='ak', sk='sk', security_token=None, project_id='project')
PARAMS = {'region': 'r', 'cluster_id': 'cluster', 'nodepool_id': 'pool', 'scale_group_name': 'extra', 'flavor': 'c7.xlarge.2'}
LIST = {'success': True, 'data': {'items': [{'metadata': {'uid': 'pool-id', 'name': 'pool'}}]}}
POOL = {'success': True, 'data': {'metadata': {'uid': 'pool-id', 'resourceVersion': 10}, 'spec': {'initialNodeCount': 2, 'extensionScaleGroups': [{'metadata': {'uid': 'old-id', 'name': 'old'}, 'spec': {'flavor': 'c7.large.2', 'az': 'az1'}}]}}}


def test_preview_and_confirm_preserve_existing_groups(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL, LIST, POOL]), patch.object(special_ops, 'run_with_body', return_value={'success': True}) as update:
        preview = special_ops.add_nodepool_scale_group(PARAMS)
        assert preview['requires_confirmation'] and not update.called
        result = special_ops.add_nodepool_scale_group({**PARAMS, 'confirmation_token': preview['confirmation_token']})
    assert result['success']
    body = update.call_args.args[4]
    assert body['spec']['ignoreInitialNodeCount'] is True
    assert 'initialNodeCount' not in body['spec']
    assert body['spec']['extensionScaleGroups'][0]['metadata']['uid'] == 'old-id'
    assert body['spec']['extensionScaleGroups'][1]['metadata'] == {'name': 'extra'}


def test_unsafe_existing_group_is_rejected():
    pool = {'success': True, 'data': {'spec': {'extensionScaleGroups': [{'metadata': {'name': 'old'}, 'spec': {}}]}}}
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, pool]), patch.object(special_ops, 'run_with_body') as update:
        result = special_ops.add_nodepool_scale_group(PARAMS)
    assert not result['success'] and not update.called


def test_changed_pool_rejects_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    changed = {'success': True, 'data': {**POOL['data'], 'metadata': {'uid': 'pool-id', 'resourceVersion': 11}}}
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL, LIST, changed]), patch.object(special_ops, 'run_with_body') as update:
        preview = special_ops.add_nodepool_scale_group(PARAMS)
        result = special_ops.add_nodepool_scale_group({**PARAMS, 'confirmation_token': preview['confirmation_token']})
    assert not result['success'] and not update.called


def test_new_group_autoscaling_is_in_preview_and_body(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**PARAMS, 'autoscaling_enabled': 'true', 'min_node_count': '1', 'max_node_count': '3', 'autoscaling_priority': '2'}
    with patch.object(special_ops, 'resolve_credentials', return_value=CTX), patch.object(special_ops, 'run', side_effect=[LIST, POOL, LIST, POOL]), patch.object(special_ops, 'run_with_body', return_value={'success': True}) as update:
        preview = special_ops.add_nodepool_scale_group(params)
        result = special_ops.add_nodepool_scale_group({**params, 'confirmation_token': preview['confirmation_token']})
    assert result['success']
    config = update.call_args.args[4]['spec']['extensionScaleGroups'][-1]['spec']['autoscaling']
    assert config == {'enable': True, 'minNodeCount': 1, 'maxNodeCount': 3, 'extensionPriority': 2}
    assert 'incur costs' in preview['preview']['warning']
