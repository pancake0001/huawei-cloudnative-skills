# Verification

Validate region, cluster ID, project ID, namespace and credentials before testing. Start with scoped read-only operations:

```bash
python3 scripts/huawei-cloud.py get --cluster-id "<cluster-id>" --region "<region>" --namespace "<namespace>" --resource namespace --name "<namespace>"
python3 scripts/huawei-cloud.py list --cluster-id "<cluster-id>" --region "<region>" --namespace "<namespace>" --resource deployment
```

Use a dedicated test namespace and temporary resources only with explicit user approval. Verify creation, rollout, scale and deletion individually. PVC `Bound`, ingress routing and HPA scaling require their respective storage, ingress and metrics dependencies; creation alone does not establish end-to-end success. Delete and verify all test resources, including any cloud resources provisioned for the test.

Create and apply use `--validate=false` by default. Review the manifest before confirmation and verify server-side acceptance and the resulting resource; client-side schema validation is disabled.
