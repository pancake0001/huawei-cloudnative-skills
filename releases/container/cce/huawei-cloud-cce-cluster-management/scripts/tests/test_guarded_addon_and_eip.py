from types import SimpleNamespace
from unittest.mock import patch

import pytest

from huawei_cloud import dispatcher, special_ops


CTX = SimpleNamespace(ak='access', sk='secret', security_token=None, project_id='project')
BASE = {'region': 'r', 'cluster_id': 'cluster'}
EIP = {'success': True, 'data': {'publicip': {'id': 'eip-id', 'port_id': None, 'status': 'DOWN'}}}
CLUSTER = {'success': True, 'data': {'status': {'endpoints': [{'type': 'Internal', 'url': 'https://internal'}]}}}
ADDONS = {'success': True, 'data': {'items': [{'metadata': {'uid': 'addon-id', 'name': 'test'}, 'spec': {'addonTemplateName': 'test', 'version': '1'}, 'status': {'status': 'running'}}]}}
TEMPLATES = {'success': True, 'data': {'items': [{'metadata': {'name': 'test'}, 'spec': {'versions': [{'version': '1'}]}}]}}


def addon_query(ctx, region, service, action, params):
    return TEMPLATES if action == 'ListAddonTemplates' else ADDONS


def test_eip_binding_requires_explicit_id_before_cloud_query():
    with patch.object(dispatcher, 'resolve_credentials') as credentials:
        result = dispatcher.dispatch_action('huawei_bind_cce_cluster_eip', BASE)
    assert result['missing_parameters'] == ['eip_id']
    credentials.assert_not_called()
    with patch.object(special_ops, 'run') as call:
        assert not special_ops.bind_cce_cluster_eip(BASE)['success']
        call.assert_not_called()


def test_bind_preview_and_one_use_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**BASE, 'eip_id': 'eip-id'}
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', side_effect=[EIP, CLUSTER, EIP, CLUSTER, EIP, CLUSTER]), patch.object(dispatcher.special_ops, 'bind_cce_cluster_eip', return_value={'success': True}) as bind:
        preview = dispatcher._bind_eip_guarded(params)
        assert preview['requires_confirmation'] and not bind.called
        result = dispatcher._bind_eip_guarded({**params, 'confirmation_token': preview['confirmation_token']})
        assert result['success'] and result['status'] == 'accepted'
        assert not dispatcher._bind_eip_guarded({**params, 'confirmation_token': preview['confirmation_token']})['success']
        bind.assert_called_once()


def test_bind_refuses_eip_that_became_associated(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**BASE, 'eip_id': 'eip-id'}
    busy = {'success': True, 'data': {'publicip': {'id': 'eip-id', 'port_id': 'other'}}}
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', side_effect=[EIP, CLUSTER, busy]), patch.object(dispatcher.special_ops, 'bind_cce_cluster_eip') as bind:
        preview = dispatcher._bind_eip_guarded(params)
        result = dispatcher._bind_eip_guarded({**params, 'confirmation_token': preview['confirmation_token']})
    assert not result['success'] and not bind.called


@pytest.mark.parametrize('eip', [{'id': 'eip-id', 'port_id': 'busy'}, {'id': 'eip-id'}])
def test_eip_binding_refuses_attached_or_unknown_association(eip):
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', return_value={'success': True, 'data': {'publicip': eip}}), patch.object(dispatcher.special_ops, 'bind_cce_cluster_eip') as bind:
        result = dispatcher._bind_eip_guarded({**BASE, 'eip_id': 'eip-id'})
    assert not result['success'] and not bind.called


@pytest.mark.parametrize('action', ['huawei_install_cce_addon', 'huawei_update_cce_addon'])
def test_addon_preview_hides_values_and_binds_request(tmp_path, monkeypatch, action):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**BASE, 'addon_template_name': 'test', 'values': '{"password":"sensitive-value"}'}
    if action == 'huawei_update_cce_addon':
        params['addon_id'] = 'addon-id'
        params['addon_version'] = '1'
    handler = 'install_cce_addon' if action == 'huawei_install_cce_addon' else 'update_cce_addon'
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', side_effect=addon_query), patch.object(dispatcher.special_ops, handler, return_value={'success': True}) as call:
        preview = dispatcher._addon_guarded(params, action)
        assert preview['requires_confirmation'] and 'sensitive-value' not in str(preview) and not call.called
        changed = dispatcher._addon_guarded({**params, 'values': '{}', 'confirmation_token': preview['confirmation_token']}, action)
        assert not changed['success']
        result = dispatcher._addon_guarded({**params, 'confirmation_token': preview['confirmation_token']}, action)
        assert result['success'] and result['status'] == 'accepted'
        call.assert_called_once()


def test_addon_invalid_json_and_unknown_target_stop():
    assert 'JSON object' in dispatcher._addon_guarded({**BASE, 'addon_template_name': 'test', 'values': '[]'}, 'huawei_install_cce_addon')['error']
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', side_effect=addon_query), patch.object(dispatcher.special_ops, 'update_cce_addon') as call:
        result = dispatcher._addon_guarded({**BASE, 'addon_template_name': 'test', 'addon_id': 'other', 'addon_version': '1'}, 'huawei_update_cce_addon')
    assert not result['success'] and not call.called


def test_addon_state_change_invalidates_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**BASE, 'addon_template_name': 'test', 'addon_id': 'addon-id', 'addon_version': '1'}
    changed = {'success': True, 'data': {'items': [{**ADDONS['data']['items'][0], 'status': {'status': 'upgrading'}}]}}
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', side_effect=[TEMPLATES, ADDONS, TEMPLATES, changed]), patch.object(dispatcher.special_ops, 'update_cce_addon') as call:
        preview = dispatcher._addon_guarded(params, 'huawei_update_cce_addon')
        result = dispatcher._addon_guarded({**params, 'confirmation_token': preview['confirmation_token']}, 'huawei_update_cce_addon')
    assert not result['success'] and not call.called


def test_addon_rejects_missing_or_unknown_version_and_bad_wait():
    params = {**BASE, 'addon_template_name': 'test', 'addon_id': 'addon-id'}
    assert 'addon_version' in dispatcher._addon_guarded(params, 'huawei_update_cce_addon')['error']
    assert 'wait_seconds' in dispatcher._addon_guarded({**params, 'wait_seconds': '601'}, 'huawei_update_cce_addon')['error']
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', side_effect=addon_query), patch.object(dispatcher.special_ops, 'update_cce_addon') as call:
        result = dispatcher._addon_guarded({**params, 'addon_version': 'unknown'}, 'huawei_update_cce_addon')
    assert not result['success'] and 'version' in result['error']
    call.assert_not_called()


def test_addon_wait_reports_running(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**BASE, 'addon_template_name': 'test', 'addon_id': 'addon-id', 'addon_version': '1', 'wait_seconds': '5'}
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', side_effect=addon_query), patch.object(dispatcher.special_ops, 'update_cce_addon', return_value={'success': True}):
        preview = dispatcher._addon_guarded(params, 'huawei_update_cce_addon')
        result = dispatcher._addon_guarded({**params, 'confirmation_token': preview['confirmation_token']}, 'huawei_update_cce_addon')
    assert result['success'] and result['status'] == 'running'


def test_addon_wait_reports_failure(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**BASE, 'addon_template_name': 'test', 'addon_id': 'addon-id', 'addon_version': '1', 'wait_seconds': '5'}
    failed = {'success': True, 'data': {'items': [{**ADDONS['data']['items'][0], 'status': {'status': 'failed'}}]}}
    calls = [TEMPLATES, ADDONS, TEMPLATES, ADDONS, failed]
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', side_effect=calls), patch.object(dispatcher.special_ops, 'update_cce_addon', return_value={'success': True}):
        preview = dispatcher._addon_guarded(params, 'huawei_update_cce_addon')
        result = dispatcher._addon_guarded({**params, 'confirmation_token': preview['confirmation_token']}, 'huawei_update_cce_addon')
    assert not result['success'] and result['status'] == 'failed'


def test_addon_request_failure_does_not_leak_details(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    params = {**BASE, 'addon_template_name': 'test'}
    failure = {'success': False, 'error': 'secret-config-value', 'data': {'error_code': 'CCE.403'}}
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', return_value=ADDONS), patch.object(dispatcher.special_ops, 'install_cce_addon', return_value=failure):
        preview = dispatcher._addon_guarded(params, 'huawei_install_cce_addon')
        result = dispatcher._addon_guarded({**params, 'confirmation_token': preview['confirmation_token']}, 'huawei_install_cce_addon')
    assert result['status'] == 'unknown' and result['error_code'] == 'CCE.403'
    assert 'secret-config-value' not in str(result)


def test_unbind_requires_visible_external_endpoint_and_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv('CCE_CONFIRM_DIR', str(tmp_path))
    cluster = {'success': True, 'data': {'status': {'endpoints': [{'type': 'External', 'url': 'https://example'}]}}}
    with patch.object(dispatcher, 'resolve_credentials', return_value=CTX), patch.object(dispatcher, 'run', return_value=cluster), patch.object(dispatcher.special_ops, 'unbind_cce_cluster_eip', return_value={'success': True}) as unbind:
        preview = dispatcher._unbind_eip_guarded(BASE)
        assert preview['requires_confirmation'] and not unbind.called
        result = dispatcher._unbind_eip_guarded({**BASE, 'confirmation_token': preview['confirmation_token']})
        assert result['success'] and result['status'] == 'accepted'
        unbind.assert_called_once()
