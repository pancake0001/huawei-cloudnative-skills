from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from huawei_cloud.special_ops import create_cce_cluster


@pytest.mark.parametrize("cluster_type,category", [("Turbo", "Turbo"), ("CCE", "CCE"), ("VirtualMachine", "CCE")])
def test_create_cluster_builds_category_and_master_zone(cluster_type, category):
    params = {"region": "cn-north-4", "cluster_name": "test-cluster", "vpc_id": "vpc",
              "subnet_id": "node-subnet", "eni_subnet_id": "pod-subnet",
              "cluster_type": cluster_type, "flavor_id": "cce.s1.small", "availability_zone": "cn-north-4a"}
    ctx = SimpleNamespace(ak="ak", sk="sk", project_id="project", security_token=None)
    client = Mock()
    client.create_cluster.return_value.metadata.uid = "cluster-id"
    with patch("huawei_cloud.special_ops.resolve_credentials", return_value=ctx), \
         patch("huawei_cloud.special_ops.run", return_value={"success": True, "data": {"subnet": {"neutron_subnet_id": "pod-neutron"}}}), \
         patch("huawei_cloud.special_ops.create_cce_client", return_value=client):
        result = create_cce_cluster(params)
    assert result["success"]
    spec = client.create_cluster.call_args.args[0].body.spec
    assert spec.category == category
    assert spec.type == "VirtualMachine"
    assert spec.masters[0].availability_zone == "cn-north-4a"
    assert spec.eni_network.subnets[0].subnet_id == "pod-neutron"


def test_invalid_cluster_type_fails_without_cloud_calls():
    result = create_cce_cluster({"region": "x", "cluster_name": "test", "vpc_id": "v", "subnet_id": "s", "cluster_type": "wrong"})
    assert not result["success"]
