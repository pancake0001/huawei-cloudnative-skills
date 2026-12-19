from types import SimpleNamespace
from unittest.mock import patch

import pytest

from huawei_cloud import preflight
from huawei_cloud.dispatcher import is_registered_action


CTX = SimpleNamespace(ak="access", sk="secret")


def test_preflight_actions_registered():
    for action in ("huawei_prepare_cce_cluster", "huawei_prepare_cce_nodepool", "huawei_prepare_cce_nodepool_resize"):
        assert is_registered_action(action)


def test_cluster_preflight_offers_vpcs_without_selecting():
    replies = [{"success": True, "data": {"vpcs": [{"id": "v1", "name": "prod", "cidr": "10.0.0.0/16"}]}}, {"success": True, "data": {"clusterFlavorSpecs": [{"name": "cce.s1.small", "nodeCapacity": 50}]}}]
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", side_effect=replies):
        result = preflight.prepare_cluster({"region": "r"})
    assert result["success"] and not result["ready"]
    assert result["candidates"]["vpcs"][0]["id"] == "v1"
    assert "vpc_id" in result["missing_parameters"]
    assert "vpc_id" not in result["parameters"]
    assert result["candidates"]["cluster_flavors"][0]["name"] == "cce.s1.small"


def test_nodepool_discovery_returns_candidates_not_a_selection():
    replies = [{"success": True, "data": {"metadata": {"name": "c"}, "spec": {"hostNetwork": {"subnet": "s1"}}}}, {"success": True, "data": [{"id": "az1", "displayName": "AZ 1"}]}, {"success": True, "data": {"flavors": [{"id": "ecs1", "vcpus": "4", "ram": 8192}]}}]
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", side_effect=replies):
        result = preflight.prepare_nodepool({"region": "r", "cluster_id": "c"})
    assert not result["ready"]
    assert result["candidates"]["availability_zones"][0]["id"] == "az1"
    assert result["candidates"]["node_flavors"][0]["id"] == "ecs1"
    assert "flavor" not in result["parameters"] and "availability_zone" not in result["parameters"]
    notes = " ".join(result["notes"])
    assert "SSH key pair" in notes and "process listings" in notes
    assert "CCE_NODE_PASSWORD" in notes and "random password" in notes and "not returned" in notes


def test_cluster_rejects_subnet_in_another_vpc():
    responses = [{"success": True, "data": {"vpc": {"id": "v1"}}}, {"success": True, "data": {"subnet": {"id": "s1", "vpc_id": "v2"}}}]
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", side_effect=responses):
        result = preflight.prepare_cluster({"region": "r", "cluster_name": "c", "vpc_id": "v1", "subnet_id": "s1", "flavor_id": "f"})
    assert not result["success"] and "does not belong" in result["error"]


def test_nodepool_preview_uses_cluster_subnet_without_exposing_password():
    data = {"success": True, "data": {"metadata": {"name": "c"}, "spec": {"category": "Turbo", "hostNetwork": {"subnet": "s1"}}}}
    params = {"region": "r", "cluster_id": "c1", "password": "secret-password", "nodepool_name": "pool", "flavor": "f", "availability_zone": "az", "root_volume_size": "40", "root_volume_type": "SSD"}
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", return_value=data):
        result = preflight.prepare_nodepool(params)
    assert result["ready"] and result["parameters"]["subnet_id"] == "s1"
    assert result["parameters"]["initial_node_count"] == "1"
    assert "secret-password" not in str(result)


def test_direct_node_preflight_uses_actual_count_and_hides_synthetic_fields():
    data = {"success": True, "data": {"metadata": {"name": "c"}, "spec": {"category": "Turbo", "hostNetwork": {"subnet": "s1"}}}}
    params = {"region": "r", "cluster_id": "c1", "flavor": "f", "availability_zone": "az", "root_volume_size": "40", "root_volume_type": "SSD", "node_count": "2"}
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", return_value=data):
        result = preflight.prepare_node(params)
    assert result['ready'] and result['parameters']['node_count'] == '2'
    assert 'nodepool_name' not in result['parameters'] and 'initial_node_count' not in result['parameters']
    assert result['checks']['eni_compatibility'] == 'not_checked'


def test_direct_node_preflight_rejects_zero_count():
    with pytest.raises(ValueError, match='positive'):
        preflight.prepare_node({'node_count': '0'})


@pytest.mark.parametrize('volumes', ['[{"size":0,"type":"SSD"}]', '[{"size":100}]', '[{"size":100,"type":"SSD","extra":"x"}]', '[{"size":true,"type":"SSD"}]'])
def test_nodepool_preflight_rejects_invalid_data_volumes(volumes):
    data = {"success": True, "data": {"metadata": {"name": "c"}, "spec": {"category": "Turbo", "hostNetwork": {"subnet": "s1"}}}}
    params = {"region": "r", "cluster_id": "c1", "nodepool_name": "pool", "flavor": "f", "availability_zone": "az", "root_volume_size": "40", "root_volume_type": "SSD", "data_volumes": volumes}
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", return_value=data):
        result = preflight.prepare_nodepool(params)
    assert not result['success'] and ('data volume' in result['error'] or 'data_volumes' in result['error'])


@pytest.mark.parametrize("args,current,expected", [({"add_count": "2"}, 3, 5), ({"remove_count": "2"}, 3, 1), ({"node_count": "0"}, 3, 0)])
def test_resize_calculates_target(args, current, expected):
    response = {"success": True, "data": {"items": [{"metadata": {"uid": "id", "name": "pool"}, "status": {"currentNode": current, "creatingNode": 0, "deletingNode": 0}}]}}
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", return_value=response):
        result = preflight.prepare_nodepool_resize({"region": "r", "cluster_id": "cluster", "nodepool_id": "pool", **args})
    assert result["ready"] and result["parameters"]["node_count"] == expected
    assert result["parameters"]["nodepool_id"] == "id"


@pytest.mark.parametrize("status,args", [({"currentNode": 1, "creatingNode": 1}, {"add_count": "1"}), ({}, {"add_count": "1"}), ({"currentNode": 1}, {"remove_count": "2"}), ({"currentNode": 1}, {"add_count": "1", "node_count": "2"})])
def test_resize_rejects_unsafe_or_ambiguous_values(status, args):
    response = {"success": True, "data": {"items": [{"metadata": {"uid": "id", "name": "pool"}, "status": status}]}}
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", return_value=response):
        result = preflight.prepare_nodepool_resize({"region": "r", "cluster_id": "cluster", "nodepool_id": "pool", **args})
    assert not result["success"]


def test_resize_rejects_duplicate_names():
    response = {"success": True, "data": {"items": [{"metadata": {"uid": "1", "name": "pool"}}, {"metadata": {"uid": "2", "name": "pool"}}]}}
    with patch.object(preflight, "resolve_credentials", return_value=CTX), patch.object(preflight, "run", return_value=response):
        result = preflight.prepare_nodepool_resize({"region": "r", "cluster_id": "cluster", "nodepool_id": "pool", "add_count": "1"})
    assert not result["success"] and "exactly one" in result["error"]
