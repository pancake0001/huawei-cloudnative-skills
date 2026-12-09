# Configuration and Storage

Replace quoted placeholders with validated user inputs before running examples. Before changes, preview the manifest, target and consequences, then obtain explicit user confirmation. Do not print Secret contents or pass secret values in commands where process listings or logs can expose them.

```bash
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get configmaps -n "<namespace>"
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get secrets -n "<namespace>"
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get pvc -n "<namespace>"
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" get storageclasses
kubectl cce --cluster-id "<cluster-id>" --region "<region>" --project-id "<project-id>" apply -f "<manifest-path>" -n "<namespace>"
```

PVC creation alone does not prove storage is usable; verify `Bound` and the application mount. Before deleting PVCs, warn about possible underlying volume deletion and data loss.
