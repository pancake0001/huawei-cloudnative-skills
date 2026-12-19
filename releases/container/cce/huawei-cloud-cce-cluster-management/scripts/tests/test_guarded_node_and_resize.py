from types import SimpleNamespace
from unittest.mock import patch

from huawei_cloud import dispatcher


CTX = SimpleNamespace(ak='access', sk='secret', security_token=None, project_id='project')
NODE = {'region': 'r', 'cluster_id': 'cluster', 'flavor': 'c7', 'availability_zone': 'az', 'root_volume_size': '50', 'root_volume_type': 'SSD'}
NODE_PREVIEW = {'success': True, 'ready': True, 'parameters': {'node_count': '1', 'subnet_id': 's'}, 'cluster': {'id': 'cluster'}}
RESIZE = {'region': 'r', 'cluster_id': 'cluster', 'nodepool_id': 'pool', 'node_count': '3'}
RESIZE_PREVIEW = {'success': True, 'ready': True, 'parameters': {'nodepool_id': 'pool-id', 'current_node_count': 1, 'node_count': 3}}


def test_direct_node_requires_matching_one_use_preview(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    monkeypatch.delenv('CCE_NODE_PASSWORD', raising=False)
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher.preflight, 'prepare_node', return_value=NODE_PREVIEW), patch.object(dispatcher.special_ops, 'create_cce_node', return_value={'success': True}) as create:
        preview = dispatcher._create_node_guarded(NODE)
        assert preview['requires_confirmation'] and preview['login_source'] == 'generated_password'
        create.assert_not_called()
        changed = dispatcher._create_node_guarded({**NODE, 'node_count': '2', 'confirmation_token': preview['confirmation_token']})
        assert not changed['success']
        result = dispatcher._create_node_guarded({**NODE, 'confirmation_token': preview['confirmation_token']})
        assert result['success'] and result['status'] == 'accepted'
        assert not dispatcher._create_node_guarded({**NODE, 'confirmation_token': preview['confirmation_token']})['success']
        create.assert_called_once()


def test_node_guard_checks_inputs_and_redacts_exceptions(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    node = {**NODE, 'password': 'private-value'}
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher.preflight, 'prepare_node', return_value=NODE_PREVIEW), patch.object(dispatcher.special_ops, 'create_cce_node', side_effect=ValueError('bad private-value')):
        preview = dispatcher._create_node_guarded(node)
        result = dispatcher._create_node_guarded({**node, 'confirmation_token': preview['confirmation_token']})
    assert result['status'] == 'unknown' and 'private-value' not in str(result)


def test_resize_rechecks_and_binds_current_count(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    changed = {**RESIZE_PREVIEW, 'parameters': {**RESIZE_PREVIEW['parameters'], 'current_node_count': 2}}
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher.preflight, 'prepare_nodepool_resize', side_effect=[RESIZE_PREVIEW, changed, RESIZE_PREVIEW, RESIZE_PREVIEW]), patch.object(dispatcher.special_ops, 'resize_node_pool', return_value={'success': True}) as resize:
        preview = dispatcher._resize_nodepool_guarded(RESIZE)
        assert preview['requires_confirmation'] and not resize.called
        assert not dispatcher._resize_nodepool_guarded({**RESIZE, 'confirmation_token': preview['confirmation_token']})['success']
        result = dispatcher._resize_nodepool_guarded({**RESIZE, 'confirmation_token': preview['confirmation_token']})
        assert result['status'] == 'accepted'
        assert resize.call_args.args[0]['expected_node_count'] == '1'
        assert not dispatcher._resize_nodepool_guarded({**RESIZE, 'confirmation_token': preview['confirmation_token']})['success']


def test_resize_rejects_old_unbound_confirmation():
    result = dispatcher._resize_nodepool_guarded({**RESIZE, 'confirm': 'true'})
    assert not result['success'] and 'confirmation_token' in result['error']
