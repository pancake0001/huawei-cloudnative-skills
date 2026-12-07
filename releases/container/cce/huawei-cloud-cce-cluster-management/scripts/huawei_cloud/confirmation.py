"""Private, one-use confirmation tokens bound to an operation and identity."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import time

TOKEN_RE = re.compile(r"^[a-f0-9]{64}$")
TTL_SECONDS = 300


def _directory():
    path = os.environ.get("CCE_CONFIRM_DIR") or os.path.join(os.path.expanduser("~"), ".cce-cluster-confirmations")
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("Confirmation directory must be owned by the current user and private (0700)")
    return path


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def fingerprints(action, params, ctx):
    # Hash credentials and full inputs without persisting their values.
    intent = {k: v for k, v in params.items() if k not in ("_action", "confirmation_token", "confirm", "ak", "sk")}
    return _digest({"action": action, "params": intent}), _digest([ctx.ak, ctx.sk, ctx.security_token, ctx.project_id])


def issue(action, params, ctx):
    root = _directory()
    now = time.time()
    for item in os.scandir(root):
        try:
            info = item.stat(follow_symlinks=False)
            if TOKEN_RE.fullmatch(item.name) and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_mtime + TTL_SECONDS < now:
                os.unlink(item.path)
        except FileNotFoundError:
            pass
    token = secrets.token_hex(32)
    digest, principal = fingerprints(action, params, ctx)
    fd = os.open(os.path.join(root, token), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"digest": digest, "principal": principal, "expires": now + TTL_SECONDS}, handle)
    return token


def consume(token, action, params, ctx):
    if not token or not TOKEN_RE.fullmatch(token):
        raise ValueError("Invalid confirmation token; request a new preview")
    path = os.path.join(_directory(), token)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            opened, current = os.fstat(handle.fileno()), os.lstat(path)
            if not stat.S_ISREG(current.st_mode) or current.st_uid != os.getuid() or opened.st_ino != current.st_ino:
                raise ValueError("Invalid confirmation token; request a new preview")
            saved = json.load(handle)
            digest, principal = fingerprints(action, params, ctx)
            if saved.get("expires", 0) < time.time():
                os.unlink(path)
                raise ValueError("Confirmation expired; request a new preview")
            if saved.get("digest") != digest or saved.get("principal") != principal:
                raise ValueError("Confirmation does not match the request or credentials")
            os.unlink(path)
    except FileNotFoundError:
        raise ValueError("Confirmation already used or not found; request a new preview")
