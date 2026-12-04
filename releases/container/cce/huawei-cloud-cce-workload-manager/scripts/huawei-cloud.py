#!/usr/bin/env python3
"""Scoped, confirmation-gated Kubernetes workload operations through kubectl cce."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import uuid

import yaml

RESOURCES = {
    'deployment': 'Deployment', 'statefulset': 'StatefulSet', 'daemonset': 'DaemonSet',
    'job': 'Job', 'cronjob': 'CronJob', 'hpa': 'HorizontalPodAutoscaler',
    'service': 'Service', 'ingress': 'Ingress', 'configmap': 'ConfigMap',
    'secret': 'Secret', 'pvc': 'PersistentVolumeClaim', 'pod': 'Pod', 'event': 'Event', 'namespace': 'Namespace',
}
READ_ONLY = {'pod', 'event'}
API_VERSIONS = {'deployment': 'apps/v1', 'statefulset': 'apps/v1', 'daemonset': 'apps/v1',
                'job': 'batch/v1', 'cronjob': 'batch/v1', 'hpa': 'autoscaling/v2',
                'service': 'v1', 'ingress': 'networking.k8s.io/v1', 'configmap': 'v1',
                'secret': 'v1', 'pvc': 'v1', 'namespace': 'v1'}
NAME = re.compile(r'^[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?$')
SENSITIVE = re.compile(r'(password|passwd|secret|token|access.?key|api.?key|private.?key|authorization|credential)', re.IGNORECASE)
TOKEN_RE = re.compile(r'^[a-f0-9]{64}$')
CONFIRM_TTL_SECONDS = 300


def redact_object(value, parent=''):
    if isinstance(value, list):
        return [redact_object(item, parent) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    is_secret = value.get('kind') == 'Secret'
    for key, item in value.items():
        if SENSITIVE.search(str(key)) or (parent == 'env' and key == 'value') or (is_secret and key in ('data', 'stringData')):
            result[key] = '***'
        else:
            result[key] = redact_object(item, str(key))
    return result


def _confirmation_dir():
    root = os.environ.get('WORKLOAD_CONFIRM_DIR') or os.path.join(os.path.expanduser('~'), '.cce-workload-confirmations')
    os.makedirs(root, mode=0o700, exist_ok=True)
    info = os.lstat(root)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('Confirmation directory must be owned by the current user and private (0700)')
    return root


def issue_confirmation(digest, principal):
    root = _confirmation_dir()
    now = time.time()
    for item in os.scandir(root):
        try:
            info = item.stat(follow_symlinks=False)
            if TOKEN_RE.fullmatch(item.name) and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_mtime + CONFIRM_TTL_SECONDS < now:
                os.unlink(item.path)
        except FileNotFoundError:
            pass
    token = secrets.token_hex(32)
    path = os.path.join(root, token)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump({'digest': digest, 'principal': principal, 'expires': time.time() + CONFIRM_TTL_SECONDS}, f)
    return token


def consume_confirmation(token, digest, principal):
    if not token or not TOKEN_RE.fullmatch(token):
        raise ValueError('Invalid confirmation token; request a new preview')
    path = os.path.join(_confirmation_dir(), token)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd, 'r', encoding='utf-8') as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            opened, current = os.fstat(f.fileno()), os.lstat(path)
            if not stat.S_ISREG(current.st_mode) or current.st_uid != os.getuid() or opened.st_ino != current.st_ino:
                raise ValueError('Invalid confirmation token; request a new preview')
            saved = json.load(f)
            if saved.get('expires', 0) < time.time():
                os.unlink(path)
                raise ValueError('Confirmation expired; request a new preview')
            if saved.get('digest') != digest or saved.get('principal') != principal:
                raise ValueError('Confirmation does not match this request or credential; request a new preview')
            os.unlink(path)
    except FileNotFoundError:
        raise ValueError('Confirmation already used or not found; request a new preview')


def safe_diagnostic(text, env):
    text = text or ''
    for secret in (env.get('HW_ACCESS_KEY'), env.get('HW_SECRET_KEY'), env.get('HW_SECURITY_TOKEN')):
        if secret:
            text = text.replace(secret, '***')
    return text[:1000]


def execute(command, env, stdin=None, timeout=45):
    try:
        return subprocess.run(command, input=stdin, capture_output=True, text=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError('Command timed out; operation status may be unknown')


def hcloud(args, env):
    auth = []
    if env.get('HW_ACCESS_KEY') and env.get('HW_SECRET_KEY'):
        auth = ['--cli-access-key='+env['HW_ACCESS_KEY'], '--cli-secret-key='+env['HW_SECRET_KEY']]
        if env.get('HW_SECURITY_TOKEN'):
            auth.append('--cli-security-token='+env['HW_SECURITY_TOKEN'])
    p = execute(['hcloud'] + args + ['--cli-output=json'] + auth, env)
    try:
        result = json.loads(p.stdout)
    except json.JSONDecodeError:
        diagnostic = safe_diagnostic(p.stderr or p.stdout, env)
        raise ValueError('hcloud request failed or returned non-JSON output' + (': ' + diagnostic if diagnostic else ''))
    if p.returncode or not isinstance(result, dict) or result.get('error_code') or result.get('error'):
        message = str(result.get('error_msg') or result.get('message') or 'cloud API error') if isinstance(result, dict) else 'unexpected response'
        raise ValueError('hcloud request failed: ' + safe_diagnostic(message, env)[:400])
    return result


def validated_target(args, env):
    project = args.project_id or env.get('HW_PROJECT_ID')
    if not project:
        data = hcloud(['IAM', 'KeystoneListProjects', '--name='+args.region, '--cli-region='+args.region], env)
        matches = [x['id'] for x in data.get('projects', []) if x.get('name') == args.region and x.get('id')]
        if len(matches) != 1:
            raise ValueError('Unable to resolve a unique project_id for region')
        project = matches[0]
    try:
        parsed = str(uuid.UUID(args.cluster_id))
        cluster = parsed if parsed == args.cluster_id.lower() else None
    except ValueError:
        cluster = None
    if not cluster:
        data = hcloud(['CCE', 'ListClusters', '--project_id='+project, '--cli-region='+args.region], env)
        matches = [(item.get('metadata') or {}).get('uid') for item in data.get('items', [])
                   if (item.get('metadata') or {}).get('name') == args.cluster_id]
        if len(matches) != 1 or not matches[0]:
            raise ValueError('Cluster name is missing or ambiguous; provide the correct cluster_id')
        try:
            cluster = str(uuid.UUID(matches[0]))
        except ValueError:
            raise ValueError('Resolved cluster ID is not a valid UUID')
    result = hcloud(['CCE', 'ShowCluster', '--cluster_id='+cluster, '--project_id='+project, '--cli-region='+args.region], env)
    if (result.get('metadata') or {}).get('uid') != cluster:
        raise ValueError('Cluster validation failed; provide the correct region and cluster_id')
    return cluster, project


def workload_ready(resource, data):
    metadata, spec, status = data.get('metadata') or {}, data.get('spec') or {}, data.get('status') or {}
    for condition in status.get('conditions') or []:
        if condition.get('type') == 'Progressing' and condition.get('status') == 'False' and condition.get('reason') == 'ProgressDeadlineExceeded':
            raise ValueError('Workload exceeded its rollout deadline')
    generation, observed = metadata.get('generation'), status.get('observedGeneration')
    if not isinstance(generation, int) or not isinstance(observed, int) or observed < generation:
        return False
    if resource == 'daemonset':
        desired = status.get('desiredNumberScheduled')
        return isinstance(desired, int) and desired > 0 and all(status.get(k) == desired for k in ('updatedNumberScheduled', 'numberReady', 'numberAvailable')) and status.get('numberUnavailable', 0) == 0
    desired = spec.get('replicas', 1)
    if not isinstance(desired, int) or desired < 0:
        return False
    if resource == 'deployment':
        return all(status.get(k, 0) == desired for k in ('replicas', 'updatedReplicas', 'availableReplicas')) and status.get('unavailableReplicas', 0) == 0
    if resource == 'statefulset':
        counts_ready = all(status.get(k, 0) == desired for k in ('replicas', 'updatedReplicas', 'readyReplicas'))
        return counts_ready and (desired == 0 or bool(status.get('currentRevision')) and status.get('currentRevision') == status.get('updateRevision'))
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['list', 'get', 'logs', 'wait-ready', 'create', 'apply', 'patch', 'delete', 'scale', 'set-image', 'rollout-undo', 'cron-suspend', 'cron-resume'])
    parser.add_argument('--region', required=True)
    parser.add_argument('--cluster-id', required=True)
    parser.add_argument('--project-id')
    parser.add_argument('--namespace', required=True)
    parser.add_argument('--resource', choices=list(RESOURCES), required=True)
    parser.add_argument('--name')
    parser.add_argument('--manifest')
    parser.add_argument('--replicas', type=int)
    parser.add_argument('--patch-json')
    parser.add_argument('--image')
    parser.add_argument('--tail', type=int, default=1000)
    parser.add_argument('--wait-seconds', type=int, default=300)
    parser.add_argument('--container')
    parser.add_argument('--confirm-token')
    parser.add_argument('--allow-unvalidated', action='store_true')
    parser.add_argument('--insecure-upstream-tls', action='store_true', default=True)
    parser.add_argument('--cli-access-key')
    parser.add_argument('--cli-secret-key')
    parser.add_argument('--cli-security-token')
    args = parser.parse_args(argv)
    runtime_home = None
    try:
        if not NAME.fullmatch(args.namespace) or len(args.namespace) > 63:
            raise ValueError('namespace must be a valid Kubernetes name')
        if args.name and (len(args.name) > 253 or not NAME.fullmatch(args.name)):
            raise ValueError('invalid resource name')
        if (args.cli_access_key is None) != (args.cli_secret_key is None) or (args.cli_security_token and not args.cli_access_key) or (args.cli_access_key is not None and (not args.cli_access_key or not args.cli_secret_key)):
            raise ValueError('explicit credentials require both access key and secret key')
        source = os.environ.copy()
        ak = args.cli_access_key or source.get('HW_ACCESS_KEY')
        sk = args.cli_secret_key or source.get('HW_SECRET_KEY')
        token = args.cli_security_token if args.cli_access_key else source.get('HW_SECURITY_TOKEN')
        if not ak or not sk:
            raise ValueError('Credentials required: provide AK/SK via CLI or HW_ACCESS_KEY/HW_SECRET_KEY; hcloud profile alone is not supported')
        env = {k: v for k, v in source.items() if not k.startswith(('HW_', 'HUAWEI_', 'HUAWEICLOUD_', 'OS_', 'CCE_'))}
        env.update(HW_ACCESS_KEY=ak, HW_SECRET_KEY=sk)
        if token:
            env['HW_SECURITY_TOKEN'] = token
        if not args.cli_access_key and source.get('HW_PROJECT_ID'):
            env['HW_PROJECT_ID'] = source['HW_PROJECT_ID']
        runtime_home = tempfile.TemporaryDirectory(prefix='cce-workload-runtime-')
        env['HOME'] = runtime_home.name
        if args.action in ('get', 'logs', 'wait-ready', 'delete', 'scale', 'patch', 'set-image', 'rollout-undo', 'cron-suspend', 'cron-resume') and not args.name:
            raise ValueError('name is required for this action')
        if args.action == 'logs' and args.resource != 'pod':
            raise ValueError('logs requires resource=pod')
        if args.resource == 'namespace' and args.action not in ('list', 'get', 'create', 'delete'):
            raise ValueError('namespace supports list, get, create, and delete only')
        if args.resource == 'namespace' and args.name and args.name != args.namespace:
            raise ValueError('namespace target must match namespace parameter')
        if args.action == 'scale' and (args.resource not in ('deployment', 'statefulset') or args.replicas is None or not 0 <= args.replicas <= 10000):
            raise ValueError('scale requires deployment or statefulset and replicas between 0 and 10000')
        if args.action not in ('list', 'get', 'logs', 'wait-ready') and args.resource in READ_ONLY:
            raise ValueError('pod and event mutations are not supported')
        if args.action == 'wait-ready' and (args.resource not in ('deployment', 'statefulset', 'daemonset') or not 1 <= args.wait_seconds <= 900):
            raise ValueError('wait-ready requires deployment, statefulset or daemonset and wait-seconds between 1 and 900')
        if args.action in ('cron-suspend', 'cron-resume') and args.resource != 'cronjob':
            raise ValueError('cron operation requires resource=cronjob')
        if args.action in ('set-image', 'rollout-undo') and args.resource not in ('deployment', 'statefulset', 'daemonset'):
            raise ValueError('rollout operation requires deployment, statefulset, or daemonset')
        if args.action == 'set-image' and (not args.container or not NAME.fullmatch(args.container) or not args.image or args.image.startswith('-') or any(c.isspace() for c in args.image)):
            raise ValueError('set-image requires a container name and image')
        if args.action == 'logs' and not 1 <= args.tail <= 10000:
            raise ValueError('tail must be between 1 and 10000')
        document = None
        patch_data = None
        if args.action == 'patch':
            if args.resource == 'secret':
                raise ValueError('secret patch is not supported; use a reviewed manifest through stdin')
            patch_data = json.loads(args.patch_json or '{}')
            if not isinstance(patch_data, dict) or not patch_data:
                raise ValueError('patch-json must be a non-empty JSON object')
            if redact_object(patch_data) != patch_data:
                raise ValueError('patch-json contains sensitive fields; use a reviewed manifest instead')
        if args.action in ('create', 'apply'):
            if not args.manifest:
                raise ValueError('manifest is required')
            with open(args.manifest, encoding='utf-8') as f:
                documents = list(yaml.safe_load_all(f))
            if len(documents) != 1 or not isinstance(documents[0], dict):
                raise ValueError('manifest must contain exactly one resource')
            document = documents[0]
            meta = document.get('metadata') or {}
            if document.get('apiVersion') != API_VERSIONS[args.resource]:
                raise ValueError('manifest apiVersion is not supported for this resource')
            if document.get('kind') != RESOURCES[args.resource] or not isinstance(meta, dict) or not isinstance(meta.get('name'), str) or not meta.get('name'):
                raise ValueError('manifest kind and metadata.name must match the target resource')
            if not NAME.fullmatch(meta['name']) or len(meta['name']) > 253 or meta.get('namespace', args.namespace) != args.namespace:
                raise ValueError('manifest name or namespace is invalid')
            if args.name and args.name != meta['name']:
                raise ValueError('manifest name does not match name parameter')
            if args.resource == 'namespace' and meta['name'] != args.namespace:
                raise ValueError('namespace manifest name must match namespace parameter')
            args.name = meta['name']
            if args.resource != 'namespace':
                meta['namespace'] = args.namespace
            else:
                meta.pop('namespace', None)
            document['metadata'] = meta
        risk = 'R3' if args.action in ('list', 'get', 'logs', 'wait-ready') else ('R0' if args.action == 'delete' else ('R2' if args.action == 'create' and args.resource in ('configmap', 'namespace') else 'R1'))
        cluster, project = validated_target(args, env)
        intent = {'action': args.action, 'region': args.region, 'cluster_id': cluster, 'project_id': project, 'namespace': args.namespace, 'resource': args.resource, 'name': args.name, 'replicas': args.replicas, 'container': args.container, 'image': args.image, 'allow_unvalidated': args.allow_unvalidated, 'insecure_upstream_tls': args.insecure_upstream_tls, 'manifest': document, 'patch': patch_data}
        digest = hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        principal = hashlib.sha256(json.dumps([ak, sk, token], separators=(',', ':')).encode()).hexdigest()
        if risk != 'R3':
            if not args.confirm_token:
                confirmation = issue_confirmation(digest, principal)
                return {'success': False, 'requires_confirmation': True, 'risk_level': risk, 'confirmation_token': confirmation, 'expires_in_seconds': CONFIRM_TTL_SECONDS, 'preview': redact_object(intent), 'message': 'Review the redacted preview and original manifest or patch; repeat with --confirm-token after explicit approval'}
            consume_confirmation(args.confirm_token, digest, principal)
        base = ['kubectl', 'cce', '--cluster-id='+cluster, '--region='+args.region, '--project-id='+project]
        if args.insecure_upstream_tls:
            base.insert(2, '--cce-insecure-upstream-tls=true')
        if args.action == 'wait-ready':
            deadline = time.monotonic() + args.wait_seconds
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                p = execute(base + ['get', args.resource, args.name, '-n', args.namespace, '-o', 'json'], env, timeout=min(30, max(1, remaining)))
                if p.returncode:
                    raise ValueError('Readiness query failed: ' + safe_diagnostic(p.stderr, env))
                data = json.loads(p.stdout)
                if workload_ready(args.resource, data):
                    return {'success': True, 'risk_level': risk, 'cluster_id': cluster, 'namespace': args.namespace, 'result': redact_object(data)}
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(5, remaining))
            raise ValueError('Readiness wait timed out; inspect workload state and conditions')
        if args.action == 'list': cmd = ['get', args.resource] + ([] if args.resource == 'namespace' else ['-n', args.namespace]) + ['-o', 'json']
        elif args.action == 'get': cmd = ['get', args.resource, args.name] + ([] if args.resource == 'namespace' else ['-n', args.namespace]) + ['-o', 'json']
        elif args.action == 'logs': cmd = ['logs', args.name, '-n', args.namespace, '--tail='+str(args.tail)] + (['-c', args.container] if args.container else [])
        elif args.action in ('create', 'apply'): cmd = [args.action, '-f', '-'] + (['--validate=false'] if args.allow_unvalidated else [])
        elif args.action == 'delete': cmd = ['delete', args.resource, args.name] + ([] if args.resource == 'namespace' else ['-n', args.namespace]) + ['--wait=false']
        elif args.action == 'scale': cmd = ['scale', args.resource+'/'+args.name, '-n', args.namespace, '--replicas='+str(args.replicas)]
        elif args.action == 'patch': cmd = ['patch', args.resource, args.name, '-n', args.namespace, '--type=merge', '-p', json.dumps(patch_data)]
        elif args.action == 'set-image': cmd = ['set', 'image', args.resource+'/'+args.name, args.container+'='+args.image, '-n', args.namespace]
        elif args.action == 'rollout-undo': cmd = ['rollout', 'undo', args.resource+'/'+args.name, '-n', args.namespace]
        else: cmd = ['patch', 'cronjob', args.name, '-n', args.namespace, '--type=merge', '-p', json.dumps({'spec': {'suspend': args.action == 'cron-suspend'}})]
        p = execute(base+cmd, env, json.dumps(document) if document else None, timeout=60)
        if p.returncode:
            message = p.stderr[:1000]
            for secret in (env.get('HW_ACCESS_KEY'), env.get('HW_SECRET_KEY'), env.get('HW_SECURITY_TOKEN')):
                if secret: message = message.replace(secret, '***')
            return {'success': False, 'risk_level': risk, 'error': message or 'kubectl cce failed'}
        if args.resource == 'secret' and args.action in ('get', 'list'):
            data = json.loads(p.stdout)
            entries = data.get('items', []) if args.action == 'list' else [data]
            output = [{'name': x.get('metadata', {}).get('name'), 'namespace': x.get('metadata', {}).get('namespace'), 'type': x.get('type')} for x in entries]
        elif args.action in ('get', 'list'):
            output = redact_object(json.loads(p.stdout))
        else:
            output = p.stdout[:100000]
        return {'success': True, 'risk_level': risk, 'cluster_id': cluster, 'namespace': args.namespace, 'result': output}
    except (ValueError, OSError, yaml.YAMLError, json.JSONDecodeError) as e:
        return {'success': False, 'error': str(e)}
    finally:
        if runtime_home:
            runtime_home.cleanup()


if __name__ == '__main__':
    result = main()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result.get('success') else 1)
