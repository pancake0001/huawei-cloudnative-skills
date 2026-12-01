# Verification

Validate region, cluster ID, project ID, namespace and credentials before testing. Start with scoped read-only operations:

```bash
python3 scripts/huawei-cloud.py get --cluster-id "$CLUSTER_ID" --region "$REGION" --project-id "$PROJECT_ID" --namespace "$NAMESPACE" --resource namespace --name "$NAMESPACE"
python3 scripts/huawei-cloud.py list --cluster-id "$CLUSTER_ID" --region "$REGION" --project-id "$PROJECT_ID" --namespace "$NAMESPACE" --resource deployment
```

Use a dedicated test namespace and temporary resources only with explicit user approval. Verify creation, rollout, scale and deletion individually. PVC `Bound`, ingress routing and HPA scaling require their respective storage, ingress and metrics dependencies; creation alone does not establish end-to-end success. Delete and verify all test resources, including any cloud resources provisioned for the test.

If apply fails specifically while fetching OpenAPI, follow the reviewed `--validate=false` retry procedure in SKILL.md; do not treat other failures as validation failures.
