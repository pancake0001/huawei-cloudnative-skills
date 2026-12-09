import importlib.util
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

path = Path(__file__).parents[1] / 'scripts' / 'huawei-cloud.py'
spec = importlib.util.spec_from_file_location('workload', path)
workload = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workload)
real_validate = workload.validated_target

CLUSTER = '616694c4-eb18-11f1-a4ea-0255ac100242'
COMMON = ['--region', 'cn-north-4', '--cluster-id', CLUSTER, '--project-id', 'project', '--namespace', 'test']


def test_hcloud_forwards_domain_id():
    env = {'HW_ACCESS_KEY': 'test-ak', 'HW_SECRET_KEY': 'test-sk', 'CCE_SKILL_DOMAIN_ID': 'account-id'}
    with patch.object(workload, 'execute_read', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as call:
        workload.hcloud(['CCE', 'ListClusters'], env)
    assert '--cli-domain-id=account-id' in call.call_args.args[0]


def test_platform_token_is_accepted_without_propagation():
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as call:
        workload.main(['get'] + COMMON + ['--resource', 'pod', '--name', 'test', '--domain_id', 'account-id', '--x_user_auth_token', 'unused-secret'])
    assert 'unused-secret' not in str(call.call_args)


def test_workload_ready_checks_observed_status_and_revision():
    data = {'metadata': {'generation': 2}, 'spec': {'replicas': 1}, 'status': {'observedGeneration': 2, 'replicas': 1, 'updatedReplicas': 1, 'availableReplicas': 1}}
    assert workload.workload_ready('deployment', data)
    data['status']['observedGeneration'] = 1
    assert not workload.workload_ready('deployment', data)
    assert not workload.workload_ready('deployment', {})
    data['status'] = {'observedGeneration': 2, 'replicas': 1, 'updatedReplicas': 1, 'readyReplicas': 1, 'currentRevision': 'a', 'updateRevision': 'b'}
    assert not workload.workload_ready('statefulset', data)
    data['status']['updateRevision'] = 'a'
    assert workload.workload_ready('statefulset', data)
    data['status'] = {'observedGeneration': 2, 'desiredNumberScheduled': 1, 'updatedNumberScheduled': 1, 'numberReady': 1, 'numberAvailable': 1}
    assert workload.workload_ready('daemonset', data)
    data['status']['numberAvailable'] = 0
    assert not workload.workload_ready('daemonset', data)


def test_wait_ready_polls_without_watch():
    body = {'metadata': {'generation': 1}, 'spec': {'replicas': 1}, 'status': {'observedGeneration': 1, 'replicas': 1, 'updatedReplicas': 1, 'availableReplicas': 1}}
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, json.dumps(body), '')) as execute:
        result = workload.main(['wait-ready'] + COMMON + ['--resource', 'deployment', '--name', 'app'])
    assert result['success']
    assert not any('watch' in arg for arg in execute.call_args.args[0])


def test_rollout_deadline_and_unavailable_condition():
    data = {'metadata': {'generation': 1}, 'spec': {'replicas': 1}, 'status': {'observedGeneration': 1, 'conditions': [{'type': 'Progressing', 'status': 'False', 'reason': 'ProgressDeadlineExceeded'}]}}
    with pytest.raises(ValueError, match='deadline'):
        workload.workload_ready('deployment', data)


def test_hcloud_json_error_redacts_credentials():
    env = {'HW_ACCESS_KEY': 'test-ak', 'HW_SECRET_KEY': 'test-sk'}
    response = subprocess.CompletedProcess([], 1, json.dumps({'error_code': 'bad', 'message': 'credential test-sk rejected'}), '')
    with patch.object(workload, 'execute', return_value=response), pytest.raises(ValueError) as exc:
        workload.hcloud(['CCE', 'ListClusters'], env)
    assert 'test-sk' not in str(exc.value)


@pytest.fixture(autouse=True)
def target(tmp_path):
    confirmation_dir = tmp_path / 'confirmations'
    with patch.dict(workload.os.environ, {'HW_ACCESS_KEY': 'test-ak', 'HW_SECRET_KEY': 'test-sk', 'WORKLOAD_CONFIRM_DIR': str(confirmation_dir)}, clear=False), \
         patch.object(workload, 'validated_target', return_value=(CLUSTER, 'project')):
        yield


def test_create_requires_token_and_binds_manifest(tmp_path):
    path = tmp_path / 'cm.yaml'
    path.write_text('apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: settings\ndata:\n  mode: one\n')
    args = ['create'] + COMMON + ['--resource', 'configmap', '--manifest', str(path)]
    preview = workload.main(args)
    assert preview['requires_confirmation'] and preview['risk_level'] == 'R2'
    old_token = preview['confirmation_token']
    path.write_text(path.read_text().replace('one', 'two'))
    result = workload.main(args + ['--confirm-token', old_token])
    assert not result['success'] and 'does not match' in result['error']


@pytest.mark.parametrize('action', ['create', 'apply'])
def test_manifest_mutations_disable_openapi_validation_by_default(action, tmp_path):
    path = tmp_path / 'cm.yaml'
    path.write_text('apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: settings\ndata:\n  mode: one\n')
    args = [action] + COMMON + ['--resource', 'configmap', '--manifest', str(path)]
    preview = workload.main(args)
    assert preview['preview']['allow_unvalidated'] is True
    assert 'validation is disabled' in preview['warnings'][0]
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, 'ok', '')) as call:
        result = workload.main(args + ['--confirm-token', preview['confirmation_token']])
    assert result['success']
    assert '--validate=false' in call.call_args.args[0]


def test_delete_is_r0_and_never_executes_before_confirmation():
    with patch.object(workload, 'execute') as execute:
        result = workload.main(['delete'] + COMMON + ['--resource', 'deployment', '--name', 'app'])
    assert result['risk_level'] == 'R0' and result['requires_confirmation']
    execute.assert_not_called()


def test_apply_refuses_multidoc_and_namespace_mismatch(tmp_path):
    path = tmp_path / 'bad.yaml'
    path.write_text('apiVersion: v1\nkind: ConfigMap\nmetadata: {name: x, namespace: other}\n')
    result = workload.main(['apply'] + COMMON + ['--resource', 'configmap', '--manifest', str(path)])
    assert not result['success'] and 'namespace' in result['error']
    path.write_text('apiVersion: v1\nkind: ConfigMap\nmetadata: {name: x}\n---\nkind: Secret\n')
    result = workload.main(['apply'] + COMMON + ['--resource', 'configmap', '--manifest', str(path)])
    assert not result['success'] and 'exactly one' in result['error']


def test_manifest_rejects_non_string_name(tmp_path):
    manifest = tmp_path / 'bad.yaml'
    manifest.write_text('apiVersion: v1\nkind: ConfigMap\nmetadata: {name: 123}\n')
    result = workload.main(['create'] + COMMON + ['--resource', 'configmap', '--manifest', str(manifest)])
    assert not result['success'] and 'metadata.name' in result['error']


def test_secrets_are_metadata_only():
    body = {'metadata': {'name': 'secret', 'namespace': 'test'}, 'type': 'Opaque', 'data': {'key': 'sensitive'}}
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, json.dumps(body), '')):
        result = workload.main(['get'] + COMMON + ['--resource', 'secret', '--name', 'secret'])
    assert result['success'] and 'sensitive' not in json.dumps(result)


def test_workload_environment_values_and_sensitive_keys_are_redacted():
    body = {'spec': {'template': {'spec': {'containers': [{'env': [{'name': 'DATABASE_URL', 'value': 'sensitive-value'}]}]}}}, 'token': 'sensitive-token'}
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, json.dumps(body), '')):
        result = workload.main(['get'] + COMMON + ['--resource', 'deployment', '--name', 'app'])
    assert result['success'] and 'sensitive-value' not in json.dumps(result) and 'sensitive-token' not in json.dumps(result)


def test_scale_rejects_missing_target_and_negative_replicas():
    result = workload.main(['scale'] + COMMON + ['--resource', 'deployment', '--name', 'app', '--replicas', '-1'])
    assert not result['success']


def test_patch_confirmation_binds_payload_and_secret_patch_is_rejected():
    args = ['patch'] + COMMON + ['--resource', 'deployment', '--name', 'app', '--patch-json', '{"spec":{"replicas":2}}']
    preview = workload.main(args)
    assert preview['requires_confirmation'] and preview['risk_level'] == 'R1'
    changed = workload.main(args[:-1] + ['{"spec":{"replicas":3}}', '--confirm-token', preview['confirmation_token']])
    assert not changed['success'] and 'does not match' in changed['error']
    assert not workload.main(['patch'] + COMMON + ['--resource', 'secret', '--name', 's', '--patch-json', '{"data":{}}'])['success']


def test_confirmed_scale_calls_only_scoped_kubectl():
    args = ['scale'] + COMMON + ['--resource', 'deployment', '--name', 'app', '--replicas', '2']
    preview = workload.main(args)
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, 'scaled', '')) as execute:
        result = workload.main(args + ['--confirm-token', preview['confirmation_token']])
    assert result['success'] and result['risk_level'] == 'R1'
    cmd = execute.call_args.args[0]
    assert cmd[:2] == ['kubectl', 'cce'] and '--project-id=project' in cmd
    assert '--cce-insecure-upstream-tls=true' in cmd
    assert '-n' in cmd and 'test' in cmd and '--replicas=2' in cmd


def test_confirmation_is_one_time_and_bound_to_credentials():
    args = ['scale'] + COMMON + ['--resource', 'deployment', '--name', 'app', '--replicas', '2']
    preview = workload.main(args)
    token = preview['confirmation_token']
    changed = workload.main(args + ['--cli-access-key', 'other', '--cli-secret-key', 'other-secret', '--confirm-token', token])
    assert not changed['success'] and 'credential' in changed['error']
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, 'scaled', '')) as execute:
        assert workload.main(args + ['--confirm-token', token])['success']
        replay = workload.main(args + ['--confirm-token', token])
    assert not replay['success'] and 'already used' in replay['error']
    assert execute.call_count == 1


def test_confirmation_expires():
    args = ['delete'] + COMMON + ['--resource', 'deployment', '--name', 'app']
    with patch.object(workload.time, 'time', return_value=1000):
        token = workload.main(args)['confirmation_token']
    with patch.object(workload.time, 'time', return_value=1301):
        result = workload.main(args + ['--confirm-token', token])
    assert not result['success'] and 'expired' in result['error']


def test_secret_preview_redacts_values(tmp_path):
    path = tmp_path / 'secret.yaml'
    path.write_text('apiVersion: v1\nkind: Secret\nmetadata: {name: credentials}\nstringData: {api: private-value}\n')
    preview = workload.main(['create'] + COMMON + ['--resource', 'secret', '--manifest', str(path)])
    assert preview['requires_confirmation'] and 'private-value' not in json.dumps(preview)
    assert preview['preview']['manifest']['stringData'] == '***'


def test_profile_alone_is_rejected():
    with patch.dict(workload.os.environ, {'HW_ACCESS_KEY': '', 'HW_SECRET_KEY': ''}, clear=True):
        result = workload.main(['list'] + COMMON + ['--resource', 'pod'])
    assert not result['success'] and 'profile alone is not supported' in result['error']


def test_namespace_manifest_must_match_target(tmp_path):
    path = tmp_path / 'ns.yaml'
    path.write_text('apiVersion: v1\nkind: Namespace\nmetadata: {name: other}\n')
    result = workload.main(['create'] + COMMON + ['--resource', 'namespace', '--manifest', str(path)])
    assert not result['success'] and 'namespace' in result['error']


def test_user_credentials_are_isolated():
    args = ['get'] + COMMON + ['--resource', 'pod', '--name', 'pod', '--cli-access-key', 'explicit-ak', '--cli-secret-key', 'explicit-sk']
    with patch.dict(workload.os.environ, {'HW_SECURITY_TOKEN': 'stale', 'HUAWEI_AK': 'legacy', 'CCE_ENDPOINT': 'other'}, clear=False), \
         patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as execute:
        result = workload.main(args)
    assert result['success']
    env = execute.call_args.args[1]
    assert env['HW_ACCESS_KEY'] == 'explicit-ak'
    assert 'HW_SECURITY_TOKEN' not in env and 'HUAWEI_AK' not in env and 'CCE_ENDPOINT' not in env


def test_credential_aliases_are_forwarded_and_environment_isolated():
    args = ['get'] + COMMON + ['--resource', 'pod', '--name', 'pod', '--ak', 'input-ak', '--sk=input-sk', '--security_token', 'input-token']
    with patch.dict(workload.os.environ, {'HW_ACCESS_KEY': 'stale-ak', 'HW_SECRET_KEY': 'stale-sk', 'HW_SECURITY_TOKEN': 'stale-token'}, clear=False), \
         patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as execute:
        result = workload.main(args)
    assert result['success']
    env = execute.call_args.args[1]
    assert env['HW_ACCESS_KEY'] == 'input-ak' and env['HW_SECRET_KEY'] == 'input-sk' and env['HW_SECURITY_TOKEN'] == 'input-token'


def test_conflicting_credential_aliases_and_empty_token_are_rejected():
    args = ['get'] + COMMON + ['--resource', 'pod', '--name', 'pod']
    with pytest.raises(SystemExit):
        workload.main(args + ['--ak', 'first', '--cli-access-key', 'second', '--sk', 'secret'])
    result = workload.main(args + ['--ak', 'first', '--sk', 'secret', '--security_token='])
    assert not result['success']


def test_explicit_security_token_reaches_hcloud():
    env = {'HW_ACCESS_KEY': 'input-ak', 'HW_SECRET_KEY': 'input-sk', 'HW_SECURITY_TOKEN': 'input-token'}
    with patch.object(workload, 'execute', return_value=response({'items': []})) as execute:
        workload.hcloud(['CCE', 'ListClusters', '--cli-region=region'], env)
    assert '--cli-security-token=input-token' in execute.call_args.args[0]


@pytest.mark.parametrize('action,resource,extra,risk', [
    ('delete', 'pvc', [], 'R0'), ('delete', 'namespace', ['--name', 'test'], 'R0'),
    ('scale', 'statefulset', ['--replicas', '2'], 'R1'),
    ('set-image', 'daemonset', ['--container', 'app', '--image', 'nginx:1.25'], 'R1'),
    ('rollout-undo', 'deployment', [], 'R1'), ('cron-suspend', 'cronjob', [], 'R1'),
    ('cron-resume', 'cronjob', [], 'R1'), ('patch', 'service', ['--patch-json', '{"metadata":{"labels":{"x":"y"}}}'], 'R1'),
])
def test_mutations_always_require_confirmation(action, resource, extra, risk):
    name = [] if '--name' in extra else ['--name', 'app']
    with patch.object(workload, 'execute') as execute:
        result = workload.main([action] + COMMON + ['--resource', resource] + name + extra)
    assert result['requires_confirmation'] and result['risk_level'] == risk
    execute.assert_not_called()


def test_user_error_does_not_fallback_to_other_cluster():
    args = ['get'] + COMMON + ['--resource', 'pod', '--name', 'app']
    with patch.object(workload, 'validated_target', side_effect=ValueError('invalid cluster')), patch.object(workload, 'execute') as execute:
        result = workload.main(args)
    assert not result['success'] and 'invalid cluster' in result['error']
    execute.assert_not_called()


def response(body, code=0, stderr=''):
    return subprocess.CompletedProcess([], code, json.dumps(body), stderr)


def test_locate_returns_all_exact_matches_without_selecting():
    found = {'metadata': {'name': 'app'}, 'spec': {'replicas': 2}, 'status': {'readyReplicas': 1}}
    missing = response({}, 1, 'Error from server (NotFound): not found')
    with patch.object(workload, 'execute', side_effect=[response(found), response(found), missing]):
        result = workload.main(['locate'] + COMMON + ['--name', 'app'])
    assert result['success'] and result['selection_required']
    assert [item['resource'] for item in result['matches']] == ['deployment', 'statefulset']


def test_locate_fails_closed_on_permission_error():
    with patch.object(workload, 'execute', return_value=response({}, 1, 'Forbidden')):
        result = workload.main(['locate'] + COMMON + ['--name', 'app'])
    assert not result['success'] and 'Forbidden' in result['error']


def test_prepare_scale_calculates_delta_and_warns_about_hpa():
    target = {'spec': {'replicas': 3}}
    hpas = {'items': [{'metadata': {'name': 'app-hpa'}, 'spec': {'scaleTargetRef': {'kind': 'Deployment', 'name': 'app'}, 'minReplicas': 1, 'maxReplicas': 8}}]}
    with patch.object(workload, 'execute', side_effect=[response(target), response(hpas)]):
        result = workload.main(['prepare-scale'] + COMMON + ['--resource', 'deployment', '--name', 'app', '--add-replicas', '2'])
    assert result['success'] and result['current_replicas'] == 3 and result['desired_replicas'] == 5
    assert result['hpas'][0]['name'] == 'app-hpa' and 'HPA' in result['warning']


def test_prepare_scale_hpa_failure_and_invalid_delta_stop():
    args = ['prepare-scale'] + COMMON + ['--resource', 'deployment', '--name', 'app']
    with patch.object(workload, 'execute', side_effect=[response({'spec': {'replicas': 1}}), response({}, 1, 'Forbidden')]):
        assert not workload.main(args + ['--add-replicas', '1'])['success']
    with patch.object(workload, 'execute', return_value=response({'spec': {'replicas': 1}})):
        assert not workload.main(args + ['--remove-replicas', '2'])['success']
    assert not workload.main(args + ['--replicas', '2', '--add-replicas', '1'])['success']


def test_scale_expected_replicas_is_confirmation_bound():
    args = ['scale'] + COMMON + ['--resource', 'deployment', '--name', 'app', '--replicas', '5', '--expected-replicas', '3']
    token = workload.main(args)['confirmation_token']
    changed = workload.main(args[:-1] + ['4', '--confirm-token', token])
    assert not changed['success'] and 'does not match' in changed['error']
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, 'scaled', '')) as execute:
        assert workload.main(args + ['--confirm-token', token])['success']
    assert '--current-replicas=3' in execute.call_args.args[0]


@pytest.mark.parametrize('resource,extra', [('deployment', ['--image', 'nginx:1.25']), ('service', ['--port', '80', '--selector-app', 'app']), ('cronjob', ['--image', 'busybox:1.36', '--schedule', '0 * * * *'])])
def test_generate_manifest_is_read_only(resource, extra):
    with patch.object(workload, 'execute') as execute:
        result = workload.main(['generate-manifest'] + COMMON + ['--resource', resource, '--name', 'app'] + extra)
    assert result['success'] and result['manifest']['kind'] == workload.RESOURCES[resource]
    if resource == 'cronjob':
        assert result['manifest']['spec']['suspend'] is True
    if resource == 'service':
        assert result['manifest']['spec']['type'] == 'ClusterIP'
    execute.assert_not_called()


def test_read_retry_is_bounded_and_mutations_are_not_retried():
    throttled = subprocess.CompletedProcess([], 1, '', 'Error from server (TooManyRequests): 429')
    ok = response({'metadata': {'name': 'app'}})
    with patch.object(workload.time, 'sleep'), patch.object(workload, 'execute', side_effect=[throttled, ok]) as execute:
        assert workload.main(['get'] + COMMON + ['--resource', 'deployment', '--name', 'app'])['success']
        assert execute.call_count == 2
    args = ['delete'] + COMMON + ['--resource', 'deployment', '--name', 'app']
    token = workload.main(args)['confirmation_token']
    with patch.object(workload, 'execute', return_value=throttled) as execute:
        assert not workload.main(args + ['--confirm-token', token])['success']
        assert execute.call_count == 1


def test_inspect_image_change_and_secret_delete_are_read_only():
    body = {'metadata': {'uid': 'u', 'resourceVersion': '1'}, 'spec': {'template': {'spec': {'containers': [{'name': 'web', 'image': 'old'}]}}}, 'status': {'readyReplicas': 2}}
    with patch.object(workload, 'execute', return_value=response(body)):
        result = workload.main(['inspect-change'] + COMMON + ['--resource', 'deployment', '--name', 'app', '--change-action', 'set-image', '--container', 'web', '--image', 'new'])
    assert result['success'] and result['details']['current_image'] == 'old' and result['details']['desired_image'] == 'new'
    secret = {'metadata': {'uid': 'u'}, 'data': {'key': 'private-value'}}
    with patch.object(workload, 'execute', return_value=response(secret)):
        result = workload.main(['inspect-change'] + COMMON + ['--resource', 'secret', '--name', 's', '--change-action', 'delete'])
    assert result['success'] and 'private-value' not in json.dumps(result)


def test_read_retry_stops_after_three_attempts():
    throttled = subprocess.CompletedProcess([], 1, '', 'Error from server (TooManyRequests): 429')
    with patch.object(workload.time, 'sleep'), patch.object(workload, 'execute', return_value=throttled) as execute:
        result = workload.main(['get'] + COMMON + ['--resource', 'pod', '--name', 'app'])
    assert not result['success'] and result['error_type'] == 'rate_limited'
    assert execute.call_count == 3


def test_rollout_inspection_returns_revisions_without_change_cause():
    obj = response({'metadata': {'uid': 'u'}})
    history = subprocess.CompletedProcess([], 0, 'REVISION  CHANGE-CAUSE\n1         token=private-value\n2         <none>\n', '')
    with patch.object(workload, 'execute', side_effect=[obj, history]):
        result = workload.main(['inspect-change'] + COMMON + ['--resource', 'deployment', '--name', 'app', '--change-action', 'rollout-undo'])
    assert result['success'] and result['details']['revisions'] == [1, 2]
    assert 'private-value' not in json.dumps(result)


def test_service_manifest_requires_explicit_selector():
    result = workload.main(['generate-manifest'] + COMMON + ['--resource', 'service', '--name', 'service', '--port', '80'])
    assert not result['success'] and 'selector-app' in result['error']


def test_name_resolution_is_unique_and_verified():
    args = type('Args', (), {'cluster_id': 'test-cluster', 'project_id': 'project', 'region': 'cn-north-4'})()
    items = {'items': [{'metadata': {'name': 'test-cluster', 'uid': CLUSTER}}]}
    with patch.object(workload, 'hcloud', side_effect=[items, {'metadata': {'uid': CLUSTER}}]) as hcloud:
        assert real_validate(args, {}) == (CLUSTER, 'project')
        assert hcloud.call_args_list[1].args[0][1] == 'ShowCluster'
    with patch.object(workload, 'hcloud', return_value={'items': items['items'] * 2}):
        with pytest.raises(ValueError, match='ambiguous'):
            real_validate(args, {})


@pytest.mark.parametrize('resource', sorted(workload.API_VERSIONS))
def test_each_manifest_resource_requires_correct_confirmation(resource, tmp_path):
    name = 'test' if resource == 'namespace' else 'example'
    body = {'apiVersion': workload.API_VERSIONS[resource], 'kind': workload.RESOURCES[resource], 'metadata': {'name': name}}
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(body))
    args = ['create'] + COMMON + ['--resource', resource, '--manifest', str(path), '--allow-unvalidated']
    preview = workload.main(args)
    assert preview['requires_confirmation']
    assert preview['risk_level'] == ('R2' if resource in ('namespace', 'configmap') else 'R1')
    with patch.object(workload, 'execute', return_value=subprocess.CompletedProcess([], 0, 'created', '')) as execute:
        result = workload.main(args + ['--confirm-token', preview['confirmation_token']])
    assert result['success']
    cmd, _, payload = execute.call_args.args
    assert '--validate=false' in cmd and json.loads(payload)['kind'] == workload.RESOURCES[resource]
