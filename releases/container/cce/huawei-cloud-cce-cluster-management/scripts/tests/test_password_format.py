import base64
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from huawei_cloud.common import salt_password


def test_crypt_path_produces_explicit_rounds():
    fake = '$6$rounds=5000$' + 'a' * 16 + '$' + 'x' * 86
    with patch('huawei_cloud.common.secrets.choice', return_value='a'), patch.dict(sys.modules, {'crypt': SimpleNamespace(crypt=lambda *_: fake)}), patch('huawei_cloud.common.subprocess.run') as run:
        result = base64.b64decode(salt_password('Example123!')).decode()
    assert result == fake
    run.assert_not_called()


def test_openssl_fallback_passes_password_via_stdin():
    fake = '$6$rounds=5000$' + 'a' * 16 + '$' + 'x' * 86
    result = subprocess.CompletedProcess([], 0, fake + '\n', '')
    with patch.dict(sys.modules, {'crypt': None}), patch('huawei_cloud.common.secrets.choice', return_value='a'), patch('huawei_cloud.common.subprocess.run', return_value=result) as run:
        assert base64.b64decode(salt_password('Example123!')).decode() == fake
    assert run.call_args.kwargs['input'] == 'Example123!\n'
    assert 'Example123!' not in run.call_args.args[0]


def test_unavailable_hashing_fails_clearly():
    with patch.dict(sys.modules, {'crypt': None}), patch('huawei_cloud.common.subprocess.run', side_effect=FileNotFoundError):
        with pytest.raises(RuntimeError, match='SSH key or install OpenSSL'):
            salt_password('Example123!')


def test_unsupported_crypt_uses_openssl_and_rejects_invalid_output():
    invalid = subprocess.CompletedProcess([], 0, 'not-a-sha512-hash\n', '')
    with patch.dict(sys.modules, {'crypt': SimpleNamespace(crypt=lambda *_: '*0')}), patch('huawei_cloud.common.subprocess.run', return_value=invalid) as run:
        with pytest.raises(RuntimeError, match='SHA-512 crypt is unavailable'):
            salt_password('Example123!')
    run.assert_called_once()


@pytest.mark.skipif(not shutil.which('openssl'), reason='OpenSSL unavailable')
def test_real_openssl_matches_known_sha512_crypt_vector():
    with patch.dict(sys.modules, {'crypt': None}), patch('huawei_cloud.common.secrets.choice', return_value='a'):
        hashed = base64.b64decode(salt_password('Example123!')).decode()
    assert hashed == ('$6$rounds=5000$aaaaaaaaaaaaaaaa$'
                      'CRkycL07j2Dxj9jE5FtkkaOg9DObxyC/xkcMx5Yq7fg92sjPZ/ZJG5vLdHmvBI0MhDF9DkJqkJ1Cpp04sNQp1/')


def test_multiline_password_rejected():
    with pytest.raises(ValueError, match='single line'):
        salt_password('first\nsecond')
