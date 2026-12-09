import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from huawei_cloud import confirmation, dispatcher, hcloud_runner, preflight, special_ops


CTX = SimpleNamespace(ak="test-ak", sk="test-sk", security_token="test-token", project_id="project")
PARAMS = {"region": "r", "cluster_name": "cluster", "vpc_id": "vpc", "subnet_id": "subnet", "flavor_id": "flavor"}
PREVIEW = {"success": True, "parameters_complete": True, "parameters": {"cluster_name": "cluster"}, "checks": {"quota": "not_checked"}}


@pytest.fixture(autouse=True)
def confirmation_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CCE_CONFIRM_DIR", str(tmp_path / "confirmations"))


def test_create_requires_bound_one_use_confirmation():
    with patch.object(dispatcher, "resolve_credentials", return_value=CTX), patch.object(dispatcher.preflight, "prepare_cluster", return_value=PREVIEW), patch.object(dispatcher.special_ops, "create_cce_cluster", return_value={"success": True, "cluster_id": "id"}) as create:
        preview = dispatcher.dispatch_action("huawei_create_cce_cluster", PARAMS)
        assert preview["requires_confirmation"] and preview["status"] == "preview"
        create.assert_not_called()
        changed = dispatcher.dispatch_action("huawei_create_cce_cluster", {**PARAMS, "flavor_id": "other", "confirmation_token": preview["confirmation_token"]})
        assert not changed["success"] and "does not match" in changed["error"]
        result = dispatcher.dispatch_action("huawei_create_cce_cluster", {**PARAMS, "confirmation_token": preview["confirmation_token"]})
        assert result["success"] and result["status"] == "accepted"
        assert not dispatcher.dispatch_action("huawei_create_cce_cluster", {**PARAMS, "confirmation_token": preview["confirmation_token"]})["success"]
        assert create.call_count == 1


def test_create_rejects_preview_check_regression():
    changed_preview = {**PREVIEW, "checks": {"quota": "cluster_quota_available"}}
    with patch.object(dispatcher, "resolve_credentials", return_value=CTX), patch.object(dispatcher.preflight, "prepare_cluster", side_effect=[changed_preview, PREVIEW]), patch.object(dispatcher.special_ops, "create_cce_cluster") as create:
        token = dispatcher.dispatch_action("huawei_create_cce_cluster", PARAMS)["confirmation_token"]
        result = dispatcher.dispatch_action("huawei_create_cce_cluster", {**PARAMS, "confirmation_token": token})
    assert not result["success"] and "does not match" in result["error"]
    create.assert_not_called()


def test_create_wait_status_and_redacts_creation_error():
    params = {**PARAMS, "wait_seconds": "10"}
    with patch.object(dispatcher, "resolve_credentials", return_value=CTX), patch.object(dispatcher.preflight, "prepare_cluster", return_value=PREVIEW), patch.object(dispatcher.special_ops, "create_cce_cluster", return_value={"success": True, "cluster_id": "id"}), patch.object(dispatcher.special_ops, "get_cce_cluster_status", return_value={"success": True, "status": "ready"}):
        token = dispatcher.dispatch_action("huawei_create_cce_cluster", params)["confirmation_token"]
        result = dispatcher.dispatch_action("huawei_create_cce_cluster", {**params, "confirmation_token": token})
    assert result["success"] and result["status"] == "ready"
    with patch.object(dispatcher, "resolve_credentials", return_value=CTX), patch.object(dispatcher.preflight, "prepare_cluster", return_value=PREVIEW), patch.object(dispatcher.special_ops, "create_cce_cluster", return_value={"success": False, "error": "failed test-sk"}):
        token = dispatcher.dispatch_action("huawei_create_cce_cluster", PARAMS)["confirmation_token"]
        result = dispatcher.dispatch_action("huawei_create_cce_cluster", {**PARAMS, "confirmation_token": token})
    assert result["status"] == "unknown" and "test-sk" not in result["error"]


def test_confirmation_is_bound_to_identity_and_expires():
    with patch.object(confirmation.time, "time", return_value=1000):
        token = confirmation.issue("create", PARAMS, CTX)
    other = SimpleNamespace(ak="other", sk="sk", security_token=None, project_id="project")
    with patch.object(confirmation.time, "time", return_value=1001), pytest.raises(ValueError, match="credentials"):
        confirmation.consume(token, "create", PARAMS, other)
    with patch.object(confirmation.time, "time", return_value=1301), pytest.raises(ValueError, match="expired"):
        confirmation.consume(token, "create", PARAMS, CTX)


def test_preview_missing_spec_cannot_issue_confirmation():
    preview = {"success": True, "parameters_complete": False, "missing_parameters": ["flavor_id"]}
    with patch.object(dispatcher, "resolve_credentials", return_value=CTX), patch.object(dispatcher.preflight, "prepare_cluster", return_value=preview), patch.object(dispatcher.special_ops, "create_cce_cluster") as create:
        result = dispatcher.dispatch_action("huawei_create_cce_cluster", PARAMS)
    assert not result["requires_confirmation"] and "confirmation_token" not in result
    create.assert_not_called()


def test_preflight_rejects_duplicate_name_and_shows_existing():
    results = [{"success": True, "data": {"vpc": {"id": "vpc"}}}, {"success": True, "data": {"subnet": {"id": "subnet", "vpc_id": "vpc"}}}, {"success": True, "data": {"items": [{"metadata": {"name": "cluster", "uid": "old"}, "status": {"phase": "Creating"}}]}}]
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", side_effect=results):
        result = preflight.prepare_cluster(PARAMS)
    assert not result["success"] and result["existing_clusters"][0]["id"] == "old"


def test_preflight_checks_and_fallback_are_explicit():
    results = [{"success": True, "data": {"vpc": {"id": "vpc"}}}, {"success": True, "data": {"subnet": {"id": "subnet", "vpc_id": "vpc"}}}, {"success": True, "data": {"items": []}}, {"success": False, "error": "forbidden"}, {"success": True, "data": {"clusterFlavorSpecs": [{"name": "flavor", "availableMasterFlavors": [{"azs": ["az1"]}]}]}}]
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", side_effect=results):
        result = preflight.prepare_cluster({**PARAMS, "availability_zone": "az1"})
    assert result["parameters_complete"] and result["network"]["pod_subnet_fallback"]
    assert result["checks"]["cluster_name"] == "passed" and result["checks"]["quota"] == "not_checked"
    assert result["checks"]["availability_zone"] == "listed_for_flavor"


def test_preflight_blocks_exhausted_cluster_quota():
    results = [{"success": True, "data": {"vpc": {"id": "vpc"}}}, {"success": True, "data": {"subnet": {"id": "subnet", "vpc_id": "vpc"}}}, {"success": True, "data": {"items": []}}, {"success": True, "data": {"quotas": {"resources": [{"type": "cluster", "quota": 2, "used": 2}]}}}]
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", side_effect=results):
        result = preflight.prepare_cluster(PARAMS)
    assert not result["success"] and "quota" in result["error"]


def test_name_lookup_failure_never_allows_creation():
    results = [{"success": True, "data": {"vpc": {"id": "vpc"}}}, {"success": True, "data": {"subnet": {"id": "subnet", "vpc_id": "vpc"}}}, {"success": False, "error": "permission denied"}]
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", side_effect=results):
        result = preflight.prepare_cluster(PARAMS)
    assert not result["success"] and "ListClusters" in result["error"]


def test_cluster_status_states():
    with patch.object(special_ops, "resolve_credentials", return_value=CTX), patch.object(special_ops, "run", return_value={"success": True, "data": {"status": {"phase": "Available"}}}):
        assert special_ops.get_cce_cluster_status({"region": "r", "cluster_id": "id"})["status"] == "ready"
    with patch.object(special_ops, "resolve_credentials", return_value=CTX), patch.object(special_ops, "run", return_value={"success": True, "data": {"status": {"phase": "Creating"}}}):
        assert special_ops.get_cce_cluster_status({"region": "r", "cluster_id": "id"})["status"] == "in_progress"
    with patch.object(special_ops, "resolve_credentials", return_value=CTX), patch.object(special_ops, "run", return_value={"success": False, "error": "timeout"}):
        assert special_ops.get_cce_cluster_status({"region": "r", "cluster_id": "id"})["status"] == "unknown"


def test_cluster_status_waits_for_available():
    replies = [{"success": True, "data": {"status": {"phase": "Creating"}}}, {"success": True, "data": {"status": {"phase": "Available"}}}]
    with patch.object(special_ops, "resolve_credentials", return_value=CTX), patch.object(special_ops, "run", side_effect=replies) as run, patch.object(special_ops.time, "sleep"):
        result = special_ops.get_cce_cluster_status({"region": "r", "cluster_id": "id", "wait_seconds": "10", "poll_interval_seconds": "1"})
    assert result["status"] == "ready" and run.call_count == 2


def test_explicit_credentials_do_not_inherit_environment_or_profile(monkeypatch):
    hcloud_runner.set_injected_credentials("explicit-ak", "explicit-sk", None)
    monkeypatch.setenv("HW_SECURITY_TOKEN", "stale-token")
    monkeypatch.setenv("HW_PROJECT_ID", "other-project")
    try:
        with patch.object(hcloud_runner, "_fetch_project_id", return_value="project") as fetch:
            ctx = hcloud_runner.resolve_credentials(region="r")
        assert ctx.security_token is None and ctx.project_id == "project"
        assert fetch.call_args.args == ("r", "explicit-ak", "explicit-sk", None)
    finally:
        hcloud_runner.set_injected_credentials(None, None, None)


def test_project_lookup_passes_explicit_credentials_even_with_profile():
    hcloud_runner._PROJECT_ID_CACHE.clear()
    with patch.object(hcloud_runner.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, '["project"]', '')) as run:
        assert hcloud_runner._fetch_project_id("r", "ak", "sk", "token") == "project"
    assert "--cli-access-key=ak" in run.call_args.args[0]
    assert "--cli-security-token=token" in run.call_args.args[0]


def test_project_lookup_cache_is_isolated_by_identity():
    hcloud_runner._PROJECT_ID_CACHE.clear()
    replies = [subprocess.CompletedProcess([], 0, '["project-one"]', ''), subprocess.CompletedProcess([], 0, '["project-two"]', '')]
    with patch.object(hcloud_runner.subprocess, "run", side_effect=replies) as run:
        assert hcloud_runner._fetch_project_id("r", "ak1", "sk1", None) == "project-one"
        assert hcloud_runner._fetch_project_id("r", "ak2", "sk2", None) == "project-two"
    assert run.call_count == 2


def test_partial_explicit_credentials_do_not_mix_environment(monkeypatch):
    monkeypatch.setenv("HW_SECRET_KEY", "environment-sk")
    hcloud_runner.set_injected_credentials("injected-ak", None, None)
    try:
        ctx = hcloud_runner.resolve_credentials(region="r", fetch_project_id=False)
        assert ctx.ak == "injected-ak" and ctx.sk is None
    finally:
        hcloud_runner.set_injected_credentials(None, None, None)


def test_resize_rejects_stale_count_without_scaling():
    pool = {"metadata": {"uid": "pool-id", "name": "pool"}, "status": {"currentNode": 4}}
    params = {"region": "r", "cluster_id": "id", "nodepool_id": "pool", "node_count": "5", "expected_node_count": "3", "confirm": "true"}
    with patch.object(special_ops, "resolve_credentials", return_value=CTX), patch.object(special_ops, "run", return_value={"success": True, "data": {"items": [pool]}}) as run:
        result = special_ops.resize_node_pool(params)
    assert not result["success"] and "changed" in result["error"]
    assert run.call_count == 1


def test_nodepool_delete_rejects_ambiguous_names():
    pools = [{"metadata": {"uid": "one", "name": "pool"}}, {"metadata": {"uid": "two", "name": "pool"}}]
    params = {"region": "r", "cluster_id": "id", "nodepool_id": "pool", "confirm": "true"}
    with patch.object(special_ops, "resolve_credentials", return_value=CTX), patch.object(special_ops, "run", return_value={"success": True, "data": {"items": pools}}) as run:
        result = special_ops.delete_node_pool(params)
    assert not result["success"] and "exactly one" in result["error"]
    assert run.call_count == 1


def test_region_input_takes_priority_over_environment(monkeypatch):
    monkeypatch.setenv('HW_REGION_NAME', 'environment-region')
    with patch.object(dispatcher, '_handle_simple', return_value={'success': True}) as handler:
        dispatcher.dispatch_action('huawei_list_vpc', {'region': 'input-region'})
    assert handler.call_args.args[0]['region'] == 'input-region'


def test_region_environment_fallback_only_when_input_is_absent(monkeypatch):
    monkeypatch.setenv('HW_REGION_NAME', 'environment-region')
    with patch.object(dispatcher, '_handle_simple', return_value={'success': True}) as handler:
        assert dispatcher.dispatch_action('huawei_list_vpc', {})['success']
    assert handler.call_args.args[0]['region'] == 'environment-region'
    with patch.object(dispatcher, 'resolve_credentials') as credentials:
        result = dispatcher.dispatch_action('huawei_list_cce_nodes', {'region': '', 'cluster_id': 'invalid'})
    assert not result['success'] and 'region' in result['error']
    credentials.assert_not_called()
