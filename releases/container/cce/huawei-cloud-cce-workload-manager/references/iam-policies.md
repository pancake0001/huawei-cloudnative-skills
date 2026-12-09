# Permissions

The caller needs Huawei Cloud IAM permissions for CCE cluster discovery and API gateway access, plus Kubernetes RBAC permissions for the requested resource and operation. If project ID must be resolved, IAM project listing permission is also needed. Exact IAM actions depend on the account's policies; verify them against current Huawei Cloud documentation and the user's role.

Check Kubernetes authorization without exposing Secret values:

```bash
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" auth can-i create deployments -n "<namespace>"
```

On authorization failure, report the missing permission and ask the administrator to grant the least privilege required. Do not create RBAC bindings without explicit authorization.

Do not rely on `--as` impersonation through `kubectl cce` to validate another identity's permissions. In observed testing the requested impersonation was ignored and `auth whoami` still returned the original identity. Use a genuinely restricted identity and verify its effective identity before interpreting access results.
