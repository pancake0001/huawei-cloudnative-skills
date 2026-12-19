import os
import subprocess
from unittest import mock
import pytest

import huawei_cloud.hcloud_runner as hr
from huawei_cloud.hcloud_runner import (
    CredentialCtx, resolve_credentials, set_injected_credentials, kubectl_cce,
)

_ENV_CREDS = ("HW_ACCESS_KEY", "HW_SECRET_KEY", "HW_SECURITY_TOKEN", "HW_PROJECT_ID")


def setup_function():
    set_injected_credentials(None, None, None)
    hr.set_domain_id(None)
    for k in _ENV_CREDS:
        os.environ.pop(k, None)


def test_injection_resolves_and_marks_injected():
    set_injected_credentials("IAK", "ISK", "ITOK")
    ctx = resolve_credentials(region="cn-north-4", fetch_project_id=False)
    assert ctx.ak == "IAK" and ctx.sk == "ISK" and ctx.security_token == "ITOK"
    assert ctx.injected is True


def test_hcloud_password_is_redacted_from_error_command_and_json():
    ctx = CredentialCtx('access-value', 'secret-value', None, 'project')
    command = ['hcloud', 'CCE', 'CreateNode', '--spec.login.userPassword.password=hashed-password']
    response = subprocess.CompletedProcess(command, 1, '{"error":"hashed-password"}', 'failed hashed-password')
    result = hr._normalize_hcloud_result(command, response, ctx, 'CCE', 'CreateNode')
    assert 'hashed-password' not in str(result)
    assert '--spec.login.userPassword.password=***' in result['command']


def test_hcloud_password_is_redacted_from_structured_api_errors():
    ctx = CredentialCtx('access-value', 'secret-value', None, 'project')
    command = ['hcloud', 'CCE', 'CreateNode', '--spec.login.userPassword.password=hashed-password']
    response = subprocess.CompletedProcess(command, 0, '{"error_code":"bad","message":"hashed-password","extra":{"password":"hashed-password"}}', '')
    result = hr._normalize_hcloud_result(command, response, ctx, 'CCE', 'CreateNode')
    assert not result['success'] and 'hashed-password' not in str(result)


def test_env_mode_not_injected():
    os.environ["HW_ACCESS_KEY"], os.environ["HW_SECRET_KEY"] = "EAK", "ESK"
    ctx = resolve_credentials(region="cn-north-4", fetch_project_id=False)
    assert ctx.ak == "EAK" and ctx.injected is False


def test_explicit_param_overrides_injection():
    set_injected_credentials("IAK", "ISK", None)
    ctx = resolve_credentials(ak="Pak", sk="Psk", region="cn-north-4", fetch_project_id=False)
    assert ctx.ak == "Pak" and ctx.injected is False


def test_kubectl_cce_forwards_flags_when_injected():
    ctx = CredentialCtx("IAK", "ISK", "ITOK", "PID", injected=True)
    with mock.patch.object(hr.subprocess, "run") as m:
        m.return_value = mock.Mock(returncode=0, stdout="ok", stderr="")
        kubectl_cce(ctx, "cn-north-4", "c1", ["get", "nodes"])
    cmd = m.call_args.args[0]
    assert "--cli-access-key=IAK" in cmd
    assert "--cli-secret-key=ISK" in cmd
    assert "--cli-security-token=ITOK" in cmd
    assert "HW_ACCESS_KEY" not in m.call_args.kwargs["env"]


def test_kubectl_cce_env_mode_no_flags():
    os.environ["HW_ACCESS_KEY"], os.environ["HW_SECRET_KEY"] = "EAK", "ESK"
    ctx = resolve_credentials(project_id="PID", region="cn-north-4", fetch_project_id=False)
    with mock.patch.object(hr.subprocess, "run") as m:
        m.return_value = mock.Mock(returncode=0, stdout="ok", stderr="")
        kubectl_cce(ctx, "cn-north-4", "c1", ["get", "nodes"])
    cmd = m.call_args.args[0]
    assert "--project-id=PID" in cmd
    assert not any(c.startswith("--cli-access-key") for c in cmd)
    assert m.call_args.kwargs["env"].get("HW_ACCESS_KEY") == "EAK"


from huawei_cloud.huawei_cloud_entry import parse_args


def test_platform_parameters_do_not_forward_user_token():
    params, creds = parse_args(['region=r', '--domian_id', 'account', '--x_user_auth_token', 'platform-secret'])
    assert params == {'region': 'r', 'domain_id': 'account'}
    assert creds == (None, None, None)


def test_domain_id_is_forwarded_to_hcloud_and_iam():
    hr.set_domain_id('account')
    assert '--cli-domain-id=account' in hr._build_auth_args(CredentialCtx('ak', 'sk', None, 'project'))
    with mock.patch.object(hr.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout='["project"]', stderr='')) as call:
        assert hr._fetch_project_id('r', 'ak', 'sk', None) == 'project'
    assert '--cli-domain-id=account' in call.call_args.args[0]


def test_parse_args_extracts_equals_form():
    params, (ak, sk, tok) = parse_args(
        ["region=cn-north-4", "--cli-access-key=IAK", "--cli-secret-key=ISK"])
    assert params == {"region": "cn-north-4"}
    assert (ak, sk, tok) == ("IAK", "ISK", None)


def test_parse_args_extracts_space_form():
    params, (ak, sk, tok) = parse_args(
        ["--cli-access-key", "IAK", "--cli-secret-key", "ISK", "region=cn-north-4"])
    assert params == {"region": "cn-north-4"}
    assert (ak, sk, tok) == ("IAK", "ISK", None)


def test_parse_args_no_injection():
    params, inj = parse_args(["region=cn-north-4", "cluster_id=c1"])
    assert params == {"region": "cn-north-4", "cluster_id": "c1"}
    assert inj == (None, None, None)


@pytest.mark.parametrize('args', [
    ['--ak', 'input-ak', '--sk', 'input-sk', '--security_token', 'input-token'],
    ['--ak=input-ak', '--sk=input-sk', '--security_token=input-token'],
    ['ak=input-ak', 'sk=input-sk', 'security_token=input-token'],
    ['--cli-access-key=input-ak', '--sk=input-sk', '--security-token=input-token'],
])
def test_credential_aliases_share_one_explicit_source(args):
    params, credentials = parse_args(['region=r'] + args)
    assert params == {'region': 'r'}
    assert credentials == ('input-ak', 'input-sk', 'input-token')


@pytest.mark.parametrize('args', [
    ['--ak=a', '--sk=b', '--cli-access-key=different'],
    ['--ak=a'],
    ['--security_token=token'],
    ['--ak=a', '--sk=b', '--security_token='],
])
def test_alias_conflicts_or_incomplete_credentials_fail_without_values(args):
    with pytest.raises(ValueError) as exc:
        parse_args(args)
    assert 'different' not in str(exc.value) and 'token' not in str(exc.value).replace('security_token', '')


@pytest.mark.parametrize('args', [['--cli-access-key'], ['--cli-access-key='], ['--cli-security-token', '--cli-secret-key', 'value']])
def test_empty_or_missing_explicit_credential_is_rejected(args):
    with pytest.raises(ValueError, match='requires a non-empty value'):
        parse_args(args)


def test_env_credentials_are_not_mixed_between_aliases():
    with mock.patch.dict(os.environ, {'HW_ACCESS_KEY': 'hw-ak', 'HUAWEI_SK': 'legacy-sk'}, clear=True):
        ctx = resolve_credentials(region='r', fetch_project_id=False)
    assert ctx.ak == 'hw-ak' and ctx.sk is None


def test_explicit_empty_credential_does_not_fallback():
    with mock.patch.dict(os.environ, {'HW_ACCESS_KEY': 'env-ak', 'HW_SECRET_KEY': 'env-sk'}, clear=True):
        ctx = resolve_credentials(ak='', sk='', region='r', fetch_project_id=False)
    assert ctx.ak == '' and ctx.sk == ''


def test_explicit_params_override_plugin_environment():
    ctx = CredentialCtx('explicit-ak', 'explicit-sk', None, 'explicit-project', prefer_cli_credentials=True)
    stale = {'HW_ACCESS_KEY': 'stale-ak', 'HW_SECRET_KEY': 'stale-sk', 'HW_SECURITY_TOKEN': 'stale-token', 'HUAWEI_IAM_TOKEN': 'stale-iam', 'CCE_ENDPOINT': 'stale-endpoint', 'HUAWEICLOUD_SDK_AK': 'legacy-ak'}
    with mock.patch.dict(os.environ, stale, clear=False), mock.patch.object(hr.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as run:
        kubectl_cce(ctx, 'r', 'cluster', ['get', 'nodes'])
    command, env = run.call_args.args[0], run.call_args.kwargs['env']
    assert '--cli-access-key=explicit-ak' in command and '--cli-secret-key=explicit-sk' in command
    assert not any(key in env for key in stale)
    assert '--project-id=explicit-project' in command


def test_hcloud_uses_resolved_credentials_not_inherited_environment():
    ctx = CredentialCtx('env-ak', 'env-sk', 'env-token', 'project')
    with mock.patch.dict(os.environ, {'HW_ACCESS_KEY': 'stale', 'HUAWEI_IAM_TOKEN': 'stale-token'}, clear=False), mock.patch.object(hr.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as run:
        result = hr.run(ctx, 'r', 'CCE', 'ListClusters', {})
    assert result['success']
    command, env = run.call_args.args[0], run.call_args.kwargs['env']
    assert '--cli-mode=AKSK' in command and '--cli-access-key=env-ak' in command and '--cli-security-token=env-token' in command
    assert 'HW_ACCESS_KEY' not in env and 'HUAWEI_IAM_TOKEN' not in env


def test_direct_ak_sk_and_explicit_sts_token_are_kept_together():
    set_injected_credentials(None, None, 'explicit-token')
    try:
        ctx = resolve_credentials(ak='explicit-ak', sk='explicit-sk', region='r', fetch_project_id=False)
        assert ctx.security_token == 'explicit-token'
    finally:
        set_injected_credentials(None, None, None)


def test_kubectl_errors_redact_explicit_credentials():
    ctx = CredentialCtx('explicit-ak', 'explicit-sk', 'explicit-token', 'project', prefer_cli_credentials=True)
    output = subprocess.CompletedProcess([], 1, '', 'failed explicit-ak explicit-sk explicit-token')
    with mock.patch.object(hr.subprocess, 'run', return_value=output):
        result = kubectl_cce(ctx, 'r', 'cluster', ['get', 'nodes'])
    assert not result['success']
    assert all(value not in result['error'] for value in ('explicit-ak', 'explicit-sk', 'explicit-token'))


def test_input_project_id_wins_over_environment():
    with mock.patch.dict(os.environ, {'HW_ACCESS_KEY': 'a', 'HW_SECRET_KEY': 'b', 'HW_PROJECT_ID': 'environment-project'}, clear=True):
        ctx = resolve_credentials(project_id='input-project', region='r', fetch_project_id=False)
    assert ctx.project_id == 'input-project'


def test_injected_sts_token_is_forwarded_to_hcloud_and_kubectl():
    set_injected_credentials('input-ak', 'input-sk', 'input-token')
    try:
        ctx = resolve_credentials(project_id='input-project', region='r', fetch_project_id=False)
        with mock.patch.object(hr.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as run:
            hr.run(ctx, 'r', 'CCE', 'ListClusters', {})
            assert '--cli-security-token=input-token' in run.call_args.args[0]
            kubectl_cce(ctx, 'r', 'cluster', ['get', 'nodes'])
            assert '--cli-security-token=input-token' in run.call_args.args[0]
    finally:
        set_injected_credentials(None, None, None)
