from types import SimpleNamespace
from unittest.mock import patch

from huawei_cloud import dispatcher


CTX = SimpleNamespace(ak='access', sk='secret', security_token=None, project_id='project')
PARAMS = {'region': 'r', 'cluster_id': 'cluster', 'nodepool_name': 'pool', 'flavor': 'c7.xlarge.2', 'availability_zone': 'az', 'root_volume_size': '50', 'root_volume_type': 'SSD'}
PREVIEW = {'success': True, 'ready': True, 'parameters': {'initial_node_count': '1', 'subnet_id': 'subnet'}, 'cluster': {'id': 'cluster'}, 'login': {'ssh_key_provided': False, 'password_provided': False}}
POOLS = {'success': True, 'data': {'items': []}}


def test_missing_parameters_returned_together_without_cloud_calls():
    with patch.object(dispatcher, 'resolve_credentials') as credentials:
        result = dispatcher.dispatch_action('huawei_create_cce_nodepool', {'autoscaling_enabled': 'true'})
    assert result['status'] == 'needs_input'
    assert set(result['missing_parameters']) == {'region', 'cluster_id', 'nodepool_name', 'flavor', 'availability_zone', 'root_volume_size', 'root_volume_type', 'min_node_count', 'max_node_count'}
    credentials.assert_not_called()


def test_cluster_missing_flavor_is_reported_with_other_fields():
    result = dispatcher.dispatch_action('huawei_create_cce_cluster', {'region': 'r'})
    assert result['missing_parameters'] == ['cluster_name', 'vpc_id', 'subnet_id', 'flavor_id']


def test_nodepool_requires_bound_one_use_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    monkeypatch.delenv('CCE_NODE_PASSWORD', raising=False)
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher.preflight, 'prepare_nodepool', return_value=PREVIEW), patch.object(dispatcher, 'run', return_value=POOLS), patch.object(dispatcher.special_ops, 'create_node_pool', return_value={'success': True}) as create:
        preview = dispatcher._create_nodepool_guarded(PARAMS)
        assert preview['requires_confirmation'] and preview['login_source'] == 'generated_password'
        assert preview['preview']['parameters']['initial_node_count'] == '1'
        create.assert_not_called()
        changed = dispatcher._create_nodepool_guarded({**PARAMS, 'initial_node_count': '0', 'confirmation_token': preview['confirmation_token']})
        assert not changed['success']
        result = dispatcher._create_nodepool_guarded({**PARAMS, 'confirmation_token': preview['confirmation_token']})
        assert result['success'] and result['status'] == 'accepted'
        assert not dispatcher._create_nodepool_guarded({**PARAMS, 'confirmation_token': preview['confirmation_token']})['success']
        create.assert_called_once()


def test_duplicate_pool_and_wrong_count_parameter_fail_closed():
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher.preflight, 'prepare_nodepool', return_value=PREVIEW), patch.object(dispatcher, 'run', return_value={'success': True, 'data': {'items': [{'metadata': {'name': 'pool'}}]}}), patch.object(dispatcher.special_ops, 'create_node_pool') as create:
        result = dispatcher._create_nodepool_guarded(PARAMS)
        assert 'already exists' in result['error']
        result = dispatcher._create_nodepool_guarded({**PARAMS, 'node_count': '0'})
        assert 'initial_node_count' in result['error']
        create.assert_not_called()


def test_environment_password_change_requires_new_preview(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    monkeypatch.setenv('CCE_NODE_PASSWORD', 'private-one')
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher.preflight, 'prepare_nodepool', return_value=PREVIEW), patch.object(dispatcher, 'run', return_value=POOLS), patch.object(dispatcher.special_ops, 'create_node_pool') as create:
        preview = dispatcher._create_nodepool_guarded(PARAMS)
        assert preview['login_source'] == 'environment_password' and 'private-one' not in str(preview)
        monkeypatch.setenv('CCE_NODE_PASSWORD', 'private-two')
        result = dispatcher._create_nodepool_guarded({**PARAMS, 'confirmation_token': preview['confirmation_token']})
        assert not result['success']
        create.assert_not_called()


def test_resize_delta_must_use_preflight_without_cloud_calls():
    with patch.object(dispatcher, 'resolve_credentials') as credentials:
        result = dispatcher.dispatch_action('huawei_resize_cce_nodepool', {'region': 'r', 'cluster_id': 'c', 'nodepool_id': 'p', 'add_count': '2'})
    assert result['missing_parameters'] == ['node_count']
    assert 'huawei_prepare_cce_nodepool_resize' in result['hint']
    credentials.assert_not_called()


def test_pool_rejects_two_login_methods():
    result = dispatcher._create_nodepool_guarded({**PARAMS, 'ssh_key': 'key', 'password': 'secret'})
    assert not result['success'] and 'only one' in result['error'] and 'secret' not in str(result)
