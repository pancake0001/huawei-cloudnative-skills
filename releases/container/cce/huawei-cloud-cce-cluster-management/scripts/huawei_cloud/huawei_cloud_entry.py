"""Shared entry helpers (arg parsing) — importable from tests."""
import argparse
from typing import Dict, Optional, Tuple

_CREDENTIAL_FLAGS = {
    "--cli-access-key": "ak", "--ak": "ak",
    "--cli-secret-key": "sk", "--sk": "sk",
    "--cli-security-token": "security_token", "--security_token": "security_token",
    "--security-token": "security_token",
}


def parse_args(args) -> Tuple[Dict[str, str], Tuple[Optional[str], Optional[str], Optional[str]]]:
    """Parse key=value params and explicit credential flags separately.

    Supports both --flag=value and --flag value forms. Returns (params, (ak, sk, token)).
    """
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--domain_id', '--domain-id', '--domian_id', dest='domain_id')
    parser.add_argument('--x_user_auth_token', '--x-user-auth-token')
    platform, args = parser.parse_known_args(args)
    params: Dict[str, str] = {}
    if platform.domain_id is not None:
        params['domain_id'] = platform.domain_id
    credentials: Dict[str, str] = {}

    def set_credential(key: str, value: str) -> None:
        if not value:
            raise ValueError(f"{key} requires a non-empty value")
        if key in credentials and credentials[key] != value:
            raise ValueError(f"Conflicting values provided for {key}")
        credentials[key] = value

    i = 0
    while i < len(args):
        arg = args[i]
        matched = False
        for flag, key in _CREDENTIAL_FLAGS.items():
            if arg == flag:
                if i + 1 >= len(args) or not args[i + 1] or args[i + 1].startswith("--"):
                    raise ValueError(f"{flag} requires a non-empty value")
                set_credential(key, args[i + 1])
                i += 2
                matched = True
                break
            elif arg.startswith(flag + "="):
                val = arg.split("=", 1)[1]
                if not val:
                    raise ValueError(f"{flag} requires a non-empty value")
                set_credential(key, val)
                i += 1
                matched = True
                break
        if matched:
            continue
        if "=" in arg:
            k, v = arg.split("=", 1)
            if k in ("ak", "sk", "security_token"):
                set_credential(k, v)
            else:
                params[k] = v
        i += 1
    if credentials and (not credentials.get("ak") or not credentials.get("sk")):
        raise ValueError("Explicit credentials require both access key and secret key")
    return params, (credentials.get("ak"), credentials.get("sk"), credentials.get("security_token"))
