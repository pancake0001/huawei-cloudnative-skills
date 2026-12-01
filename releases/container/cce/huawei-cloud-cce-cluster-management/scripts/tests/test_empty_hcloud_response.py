import subprocess

import pytest

from huawei_cloud.hcloud_runner import CredentialCtx, _normalize_hcloud_result


@pytest.mark.parametrize("service,operation", [("CCE", "UpdateClusterEip"), ("CCE", "HibernateCluster"), ("CCE", "AwakeCluster"), ("EIP", "DeletePublicip")])
def test_known_empty_success(service, operation):
    result = subprocess.CompletedProcess([], 0, stdout="", stderr="")
    assert _normalize_hcloud_result([], result, CredentialCtx("ak", "sk", None, "project"), service, operation)["success"]


def test_other_empty_response_is_not_success():
    result = subprocess.CompletedProcess([], 0, stdout="", stderr="")
    assert not _normalize_hcloud_result([], result, CredentialCtx("ak", "sk", None, "project"), "CCE", "ListNodes")["success"]
