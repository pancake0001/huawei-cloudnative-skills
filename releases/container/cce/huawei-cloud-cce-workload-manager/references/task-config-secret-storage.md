# Configuration and Storage

Set `CLUSTER_ID`, `REGION`, `PROJECT_ID`, and `NAMESPACE` from validated user inputs. Before changes, preview the manifest, target and consequences, then obtain explicit user confirmation. Do not print Secret contents or pass secret values in commands where process listings or logs can expose them.

```bash
kubectl cce --cluster-id "$CLUSTER_ID" --region "$REGION" --project-id "$PROJECT_ID" get configmaps -n "$NAMESPACE"
kubectl cce --cluster-id "$CLUSTER_ID" --region "$REGION" --project-id "$PROJECT_ID" get secrets -n "$NAMESPACE"
kubectl cce --cluster-id "$CLUSTER_ID" --region "$REGION" --project-id "$PROJECT_ID" get pvc -n "$NAMESPACE"
kubectl cce --cluster-id "$CLUSTER_ID" --region "$REGION" --project-id "$PROJECT_ID" get storageclasses
kubectl cce --cluster-id "$CLUSTER_ID" --region "$REGION" --project-id "$PROJECT_ID" apply -f "$MANIFEST" -n "$NAMESPACE"
```

PVC creation alone does not prove storage is usable; verify `Bound` and the application mount. Before deleting PVCs, warn about possible underlying volume deletion and data loss.
