import base64
import builtins
from unittest.mock import patch

import pytest
from huawei_cloud.common import salt_password


def test_crypt_fallback_encodes_explicit_rounds():
    original_import = builtins.__import__

    def without_passlib(name, *args, **kwargs):
        if name.startswith("passlib"):
            raise ImportError("passlib unavailable")
        return original_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=without_passlib), patch("crypt.crypt", return_value="$6$rounds=5000$salt$hash"):
        result = base64.b64decode(salt_password("Example123!")).decode()
    assert result.startswith("$6$rounds=5000$")


def test_crypt_fallback_rejects_unsupported_hash():
    original_import = builtins.__import__

    def without_passlib(name, *args, **kwargs):
        if name.startswith("passlib"):
            raise ImportError("passlib unavailable")
        return original_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=without_passlib), patch("crypt.crypt", return_value="unsupported"):
        with pytest.raises(RuntimeError, match="install passlib"):
            salt_password("Example123!")
