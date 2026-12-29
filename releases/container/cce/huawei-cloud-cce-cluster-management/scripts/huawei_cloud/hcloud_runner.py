"""hcloud KooCLI execution core for CCE cluster management skill."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from typing import Any, Dict, List, Optional



class CredentialCtx:
    """Resolved credential context for hcloud/kubectl calls."""
    def __init__(self, ak: str, sk: str, security_token: Optional[str],
                 project_id: Optional[str], injected: bool = False,
                 prefer_cli_credentials: bool = False):
        self.ak = ak
        self.sk = sk
        self.security_token = security_token
        self.project_id = project_id
        self.injected = injected
        self.prefer_cli_credentials = prefer_cli_credentials


# Credentials injected by the sandbox runtime at the process entry.
# The sandbox does not nest-inject child hcloud/kubectl-cce, so the entry
# must forward these to children itself (see kubectl_cce / _fetch_project_id).
_INJECTED_AK: Optional[str] = None
_INJECTED_SK: Optional[str] = None
_INJECTED_TOKEN: Optional[str] = None
_DOMAIN_ID: Optional[str] = None


def set_domain_id(domain_id: Optional[str]) -> None:
    global _DOMAIN_ID
    _DOMAIN_ID = domain_id


def set_injected_credentials(ak: Optional[str], sk: Optional[str],
                              token: Optional[str] = None) -> None:
    """Record credentials injected by the sandbox at the entry point."""
    global _INJECTED_AK, _INJECTED_SK, _INJECTED_TOKEN
    _INJECTED_AK, _INJECTED_SK, _INJECTED_TOKEN = ak, sk, token


_PROJECT_ID_CACHE = {}
_STANDARD_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", re.IGNORECASE)
_AUTH_ENV_KEYS = {"HW_ACCESS_KEY", "HW_SECRET_KEY", "HW_SECURITY_TOKEN", "HW_PROJECT_ID", "HUAWEI_AK", "HUAWEI_SK", "HUAWEI_SECURITY_TOKEN", "HUAWEI_PROJECT_ID", "HUAWEI_IAM_TOKEN", "HUAWEI_CLOUD_AK", "HUAWEI_CLOUD_SK", "HUAWEI_CLOUD_SECURITY_TOKEN", "HUAWEI_CLOUD_PROJECT_ID", "HUAWEICLOUD_SDK_AK", "HUAWEICLOUD_SDK_SK", "HUAWEICLOUD_SDK_PROJECT_ID", "HUAWEICLOUD_SECURITY_TOKEN", "HUAWEICLOUD_PROJECT_ID", "CCE_PROJECT_ID", "OS_PROJECT_ID"}


def _without_auth_environment():
    return {key: value for key, value in os.environ.items() if key not in _AUTH_ENV_KEYS}

def resolve_credentials(
    ak: Optional[str] = None,
    sk: Optional[str] = None,
    project_id: Optional[str] = None,
    region: Optional[str] = None,
    fetch_project_id: bool = True,
) -> CredentialCtx:
    """Resolve credentials from params > injected > env vars. Auto-fetch project_id if missing.

    Set fetch_project_id=False for operations that don't need project_id
    (e.g., kubectl-cce node operations) to avoid unnecessary credential exposure.
    """
    explicit = any(value is not None for value in (ak, sk, _INJECTED_AK, _INJECTED_SK, _INJECTED_TOKEN))
    if ak is not None or sk is not None:
        access_key, secret_key = ak, sk
        token = _INJECTED_TOKEN if _INJECTED_AK is None and _INJECTED_SK is None else None
    elif explicit:
        access_key, secret_key, token = _INJECTED_AK, _INJECTED_SK, _INJECTED_TOKEN
    else:
        access_key = secret_key = None
        for ak_name, sk_name in (("HW_ACCESS_KEY", "HW_SECRET_KEY"), ("HUAWEI_AK", "HUAWEI_SK"), ("HUAWEICLOUD_SDK_AK", "HUAWEICLOUD_SDK_SK")):
            candidate_ak, candidate_sk = os.environ.get(ak_name), os.environ.get(sk_name)
            if candidate_ak or candidate_sk:
                access_key, secret_key = candidate_ak, candidate_sk
                break
        token = os.environ.get("HW_SECURITY_TOKEN")
    proj_id = project_id or (None if explicit else (os.environ.get("HW_PROJECT_ID") or os.environ.get("HUAWEI_PROJECT_ID") or os.environ.get("HUAWEICLOUD_SDK_PROJECT_ID")))
    injected = (_INJECTED_AK is not None) and ak is None and sk is None

    if fetch_project_id and not proj_id and region and access_key and secret_key:
        proj_id = _fetch_project_id(region, access_key, secret_key, token)

    return CredentialCtx(
        ak=access_key,
        sk=secret_key,
        security_token=token,
        project_id=proj_id,
        injected=injected,
        prefer_cli_credentials=explicit,
    )


def _fetch_project_id(region: str, ak: Optional[str], sk: Optional[str], token: Optional[str]) -> Optional[str]:
    """Fetch project_id via hcloud IAM KeystoneListProjects, cache in process memory."""
    identity = hashlib.sha256(json.dumps([ak, sk, token], separators=(",", ":")).encode()).hexdigest()
    cache_key = (region, identity, _DOMAIN_ID)
    if cache_key in _PROJECT_ID_CACHE:
        return _PROJECT_ID_CACHE[cache_key]

    args = [
        "hcloud", "IAM", "KeystoneListProjects",
        f"--cli-region={region}",
        "--cli-output=json",
        f"--cli-query=projects[?name=='{region}'].id",
    ]
    if _DOMAIN_ID:
        args.append(f'--cli-domain-id={_DOMAIN_ID}')
    # Resolve the project using the same credentials as the requested operation.
    if ak and sk:
        args.extend(["--cli-mode=AKSK", f"--cli-access-key={ak}", f"--cli-secret-key={sk}"])
        if token:
            args.append(f"--cli-security-token={token}")
    else:
        return None

    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace", env=_without_auth_environment())
        if r.returncode == 0:
            stdout = r.stdout.strip()
            json_start = stdout.find('[')
            if json_start >= 0:
                decoder = json.JSONDecoder()
                ids, _ = decoder.raw_decode(stdout[json_start:])
            elif stdout:
                decoder = json.JSONDecoder()
                try:
                    ids, _ = decoder.raw_decode(stdout)
                except json.JSONDecodeError:
                    ids = []
            else:
                ids = []
            if ids and len(ids) > 0:
                _PROJECT_ID_CACHE[cache_key] = ids[0]
                return ids[0]
    except Exception:
        pass
    return None


def _build_auth_args(ctx: CredentialCtx) -> list:
    """Build hcloud CLI auth arguments.

    Forward the resolved credentials so a local profile cannot select another identity.
    """
    args = []
    if _DOMAIN_ID:
        args.append(f'--cli-domain-id={_DOMAIN_ID}')
    if ctx.ak and ctx.sk:
        args.extend(["--cli-mode=AKSK", f"--cli-access-key={ctx.ak}", f"--cli-secret-key={ctx.sk}"])
        if ctx.security_token:
            args.append(f"--cli-security-token={ctx.security_token}")
    if ctx.project_id:
        args.append(f"--cli-project-id={ctx.project_id}")
    return args


def _redact_hcloud_output(text: str, ctx: CredentialCtx, limit: int = 2000, extra_secrets=()) -> str:
    """Redact credentials if hcloud echoes them in a diagnostic response."""
    redacted = text or ""
    for secret in (ctx.ak, ctx.sk, ctx.security_token, *extra_secrets):
        if secret:
            redacted = redacted.replace(secret, "***")
    return redacted[:limit]


def _redact_hcloud_command(args: List[str]) -> List[str]:
    return [re.sub(r"^(--[^=]*(?:password|secret-key|access-key|security-token)[^=]*=).*", r"\1***", arg, flags=re.IGNORECASE) for arg in args]


def _command_secrets(args: List[str]) -> list:
    secrets = []
    for arg in args:
        key, sep, value = arg.partition('=')
        if sep and value and re.search(r'password|secret-key|access-key|security-token', key, re.IGNORECASE):
            secrets.append(value)
    return secrets


def _redact_data(value, secrets):
    if isinstance(value, dict):
        return {key: ('***' if re.search(r'password|secret.?key|security.?token', str(key), re.IGNORECASE) else _redact_data(item, secrets)) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_data(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, '***')
    return value


def _parse_hcloud_output(stdout: str) -> tuple[Optional[Any], Optional[str]]:
    """Parse the JSON response without treating pure text as a successful response."""
    text = (stdout or "").strip()
    if not text:
        return None, "empty output"
    try:
        return json.loads(text), None
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
            return value, None
        except json.JSONDecodeError:
            continue
    return None, "no valid JSON object or array found"


def _normalize_hcloud_result(
    args: List[str], result: subprocess.CompletedProcess[str], ctx: CredentialCtx, service: str, operation: str
) -> Dict[str, Any]:
    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    secrets = [ctx.ak, ctx.sk, ctx.security_token, *_command_secrets(args)]
    safe_stdout = _redact_hcloud_output(stdout, ctx, extra_secrets=secrets)
    safe_stderr = _redact_hcloud_output(stderr, ctx, extra_secrets=secrets)
    command = _redact_hcloud_command(args)
    if result.returncode:
        diagnostic = safe_stderr or safe_stdout
        return {
            "success": False,
            "error": f"hcloud exited with code {result.returncode}: {diagnostic}" if diagnostic else f"hcloud exited with code {result.returncode}",
            "raw_error": diagnostic or None,
            "stdout": safe_stdout,
            "stderr": safe_stderr,
            "returncode": result.returncode,
            "command": command,
        }
    if "[USE_ERROR]" in stdout:
        return {
            "success": False,
            "error": f"hcloud usage error: {safe_stdout}",
            "raw_error": safe_stdout or None,
            "stdout": safe_stdout,
            "stderr": safe_stderr,
            "returncode": result.returncode,
            "command": command,
        }
    if not stdout and not stderr and (service, operation) in {
        ("CCE", "UpdateClusterEip"), ("CCE", "HibernateCluster"),
        ("CCE", "AwakeCluster"), ("EIP", "DeletePublicip"),
    }:
        return {"success": True, "data": {}, "message": f"{service} {operation} completed with empty response", "returncode": 0, "command": command}
    data, parse_error = _parse_hcloud_output(stdout)
    if parse_error:
        diagnostic = safe_stderr or safe_stdout
        return {
            "success": False,
            "error": f"hcloud returned non-JSON output: {diagnostic}" if diagnostic else f"hcloud returned non-JSON output: {parse_error}",
            "raw_error": diagnostic or None,
            "stdout": safe_stdout,
            "stderr": safe_stderr,
            "returncode": result.returncode,
            "command": command,
        }
    if isinstance(data, dict):
        status = data.get("status", "")
        code = data.get("code")
        error_code = data.get("error_code") or data.get("errorCode")
        if status == "Failure" or (isinstance(code, int) and code >= 400) or error_code or (isinstance(code, str) and code and data.get("message")):
            error = data.get("error_msg") or data.get("errorMessage") or data.get("message", "")
            return {
                "success": False,
                "error": _redact_hcloud_output(f"{error_code or code}: {error}", ctx, extra_secrets=secrets),
                "data": _redact_data(data, secrets),
                "raw_error": safe_stderr or safe_stdout or None,
                "stdout": safe_stdout,
                "stderr": safe_stderr,
                "returncode": result.returncode,
                "command": command,
            }
    return {"success": True, "data": _redact_data(data, secrets), "message": f"{service} {operation} completed", "returncode": result.returncode, "command": command}


def run(
    ctx: CredentialCtx,
    region: str,
    service: str,
    operation: str,
    params: Dict[str, Any],
    timeout: float = 120,
) -> Dict[str, Any]:
    """Execute hcloud command and return normalized result."""
    args = ["hcloud", service, operation, f"--cli-region={region}", "--cli-output=json"]
    args.extend(_build_auth_args(ctx))

    # Always include project_id as a hcloud param (needed for path-based APIs)
    effective_params = dict(params)
    if ctx.project_id and "project_id" not in effective_params:
        effective_params["project_id"] = ctx.project_id

    for key, value in effective_params.items():
        args.append(f"--{key}={value}")

    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace", env=_without_auth_environment())
        return _normalize_hcloud_result(args, r, ctx, service, operation)
    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"hcloud {service} {operation} timed out"}
    except json.JSONDecodeError as e:
        return {"success": False, "error": f"Failed to parse hcloud output: {e}", "raw": r.stdout[:500]}
    except Exception as e:
        return {"success": False, "error": _redact_hcloud_output(str(e), ctx, extra_secrets=_command_secrets(args)), "error_type": type(e).__name__}


def resolve_cce_cluster_id(ctx: CredentialCtx, region: str, value: str) -> Dict[str, Any]:
    """Validate a cluster UUID or resolve one exact CCE cluster-name match."""
    if _STANDARD_UUID_RE.fullmatch(value or ""):
        result = run(ctx, region, "CCE", "ShowCluster", {"cluster_id": value})
        if not result.get("success"):
            return {
                "success": False,
                "error": f"Unable to verify CCE cluster_id '{value}': {result.get('error', '')}",
                "cluster_id": value,
            }
        return {"success": True, "id": value, "resolved_from_name": False}
    # CCE ListClusters returns all items and does not accept limit or offset parameters.
    result = run(ctx, region, "CCE", "ListClusters", {})
    if not result.get("success"):
        return {"success": False, "error": f"Unable to list CCE clusters for cluster_id resolution: {result.get('error', '')}"}
    items = ((result.get("data") or {}).get("items") or [])
    matches = [item for item in items if ((item.get("metadata") or {}).get("name") == value)]
    if len(matches) == 1:
        cluster_id = (matches[0].get("metadata") or {}).get("uid")
        if _STANDARD_UUID_RE.fullmatch(cluster_id or ""):
            verification = run(ctx, region, "CCE", "ShowCluster", {"cluster_id": cluster_id})
            if not verification.get("success"):
                return {
                    "success": False,
                    "error": f"Unable to verify CCE cluster resolved from name '{value}': {verification.get('error', '')}",
                    "cluster_id": cluster_id,
                }
            return {"success": True, "id": cluster_id, "resolved_from_name": True}
    if len(matches) > 1:
        return {"success": False, "error": f"cluster_id '{value}' matched multiple CCE clusters; provide a standard UUID"}
    return {"success": False, "error": f"cluster_id must be a standard UUID. No CCE cluster named '{value}' was found"}


def run_with_body(
    ctx: CredentialCtx,
    region: str,
    service: str,
    operation: str,
    body: Dict[str, Any],
    path_params: Optional[Dict[str, Any]] = None,
    query_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute hcloud with complex nested body via --cli-jsonInput."""
    json_input = {}
    if path_params:
        json_input["path"] = path_params
    if query_params:
        json_input["query"] = query_params
    json_input["body"] = body

    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        json.dump(json_input, f)
        tmp_path = f.name

    try:
        args = ["hcloud", service, operation, f"--cli-region={region}", "--cli-output=json"]
        args.extend(_build_auth_args(ctx))
        args.append(f"--cli-jsonInput={tmp_path}")

        r = subprocess.run(args, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace", env=_without_auth_environment())
        return _normalize_hcloud_result(args, r, ctx, service, operation)
    except Exception as e:
        return {"success": False, "error": str(e), "error_type": type(e).__name__}
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass


# ============================================================
# kubectl-cce: Kubernetes operations via kubectl cce plugin (no EIP needed)
# ============================================================

def kubectl_cce(ctx: CredentialCtx, region: str, cluster_id: str,
                args: List[str], timeout: int = 120) -> Dict[str, Any]:
    """Execute a kubectl cce command against a CCE cluster.

    Uses the kubectl-cce plugin which connects through the CCE API Gateway.
    No cluster EIP or manual kubeconfig required.

    Explicit credentials are forwarded as flags; otherwise the resolved credentials
    are passed in the child environment.
    """
    if not ctx.project_id:
        return {"success": False, "error": "unable to resolve project_id for kubectl cce through IAM"}

    cmd = [
        "kubectl", "cce", "--cce-insecure-upstream-tls=true",
        f"--cluster-id={cluster_id}",
        f"--region={region}",
    ]
    cmd.append(f"--project-id={ctx.project_id}")
    explicit = ctx.injected or ctx.prefer_cli_credentials
    if explicit:
        cmd.append(f"--cli-access-key={ctx.ak}")
        cmd.append(f"--cli-secret-key={ctx.sk}")
        if ctx.security_token:
            cmd.append(f"--cli-security-token={ctx.security_token}")
    cmd.extend(args)

    # Remove inherited auth aliases, including IAM tokens, before selecting one identity.
    env = _without_auth_environment()
    if explicit:
        env.pop("CCE_ENDPOINT", None)
    else:
        if ctx.ak:
            env["HW_ACCESS_KEY"] = ctx.ak
        if ctx.sk:
            env["HW_SECRET_KEY"] = ctx.sk
        if ctx.security_token:
            env["HW_SECURITY_TOKEN"] = ctx.security_token
        if ctx.project_id:
            env["HW_PROJECT_ID"] = ctx.project_id

    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace", env=env,
        )
        if r.returncode == 0:
            raw_stdout = r.stdout.strip()
            stdout = _redact_hcloud_output(raw_stdout, ctx, limit=max(1, len(raw_stdout)))
            # Try to parse JSON output (for -o json commands)
            if stdout.startswith("{") or stdout.startswith("["):
                try:
                    data = json.loads(stdout)
                    return {"success": True, "data": data, "stdout": stdout}
                except json.JSONDecodeError:
                    pass
            return {"success": True, "stdout": stdout}
        else:
            err = _redact_hcloud_output(r.stderr.strip() or r.stdout.strip(), ctx)
            return {"success": False, "error": err, "returncode": r.returncode}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"kubectl cce command timed out ({timeout}s)"}
    except FileNotFoundError:
        return {"success": False, "error": "kubectl or kubectl-cce plugin not found. Install via huawei-cloud-kubectl-cce-installer skill."}
    except Exception as e:
        return {"success": False, "error": str(e), "error_type": type(e).__name__}
