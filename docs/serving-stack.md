# Local serving-only stack

This is a **fresh, empty development installation**, not recovery of the old
warehouse. No data ingestion, bucket initialization, schema registration, dbt
build, project creation, chart upload or schedule activation is performed.
Service startup does run Lightdash's own metadata-database migrations.

## S3 provider: RustFS (approved local replacement, 2026-11-17)

Serving uses the official
`rustfs/rustfs:1.0.6@sha256:ee717072290bec9b11abfc0365f8310b00df1cd9b3639943edae47bdef05044a`.
This pins content and upstream build provenance, **not a verified publisher
signature or vulnerability certification**. Monitor security releases and retest
upgrades; single-node local HTTP is not production/HA.

`k3s/rustfs.yaml` creates Deployment `rustfs` and a **new `rustfs-pvc`**.
Never mount, rename, reformat or reuse `minio-pvc` in RustFS. On an existing
installation, inspect the old blocked Deployment and scale only `deployment/minio`
to zero with the dedicated kubeconfig/context. Keep its Deployment and PVC for
rollback; do not inspect or modify old storage. Never reapply historical
`k3s/minio.yaml`: it would reroute the compatibility Service back to MinIO.
No data migration is implicit; copying real objects requires separate approval.

ClusterIP `minio:9000` remains the **S3 client compatibility interface**, selecting
only `app=rustfs`, with no console port. Legacy `MINIO_*` variables and the MinIO
Python SDK remain valid S3 clients. Server configuration uses native `RUSTFS_*`
variables and the existing Secret key references. No default server credentials
or `mc admin` commands are used. Console is disabled; logging uses stdout/stderr.
The new volume uses UID/GID/fsGroup 10001. A bounded root init changes only its
root directory to 10001:10001/mode 0700 because local-path hostPath provisioning
does not enforce fsGroup. It never mounts the old PVC or recursively chowns.
Startup/readiness use `/health/ready`;
`/health/live` is liveness only.

### Historical MinIO distribution blocker (superseded for serving)

The historical `minio/minio:RELEASE.2024-07-16T23-46-41Z` pull failed
at Docker Hub with `insufficient_scope: authorization failed`. There is no exact
cached local copy on the inspected daemon. The fresh cluster/PVCs are retained,
and MinIO never became ready. RustFS now replaces that serving role.
Anonymous manifest requests to the upstream-documented official alternative
`quay.io/minio/minio:RELEASE.2024-07-16T23-46-41Z` also return HTTP 401 after
the registry's public-token exchange. This is not evidence of a misspelled tag:
the [official release](https://github.com/minio/minio/releases/tag/RELEASE.2024-07-16T23-46-41Z)
exists (source commit `3535197f993dea840dcb96302ba4d883dc619097`).
No public official container manifest/digest has been verified.

The [upstream distribution notice](https://github.com/minio/minio/blob/7aac2a2c5b7c882e68c1ce017d8256be2feea27f/README.md)
now describes community distribution as source-only and the repository as
unmaintained. Historical official release binaries remain available, but
are explicitly unmaintained; a binary checksum is **not** a container digest.
Building or packaging a local container is a separate owner decision, not an
automatic mirror fallback. Do not interpret provenance as a security approval:
the [2025-10-15 security release](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z)
documents a later privilege-escalation fix.

Before attempting a historical MinIO rollback, verify the exact declared image.
Do not select a newer image, silently change registries, supply guessed registry
credentials, or replace the new cluster to fix image distribution. Restored
access to the declared tag or a separately approved, provenance-verified source
of the exact image is required. A registry mirror/archive decision belongs to
the owner, not the deployment script.
`KNOWN_ISSUES.md` #2 names a different historical suffix (`23-46-30Z` versus
the manifest's `23-46-41Z`); this discrepancy is not proof of the intended image
or permission to change it.

## Prerequisites and lifecycle

Use existing local Docker, k3d, kubectl and the provisioned repository uv
environment. These targets install no tools and contact no cloud services
(container images are pulled from their declared public registries).

```sh
make test-serving
make serving-create   # explicit one-time creation; refuses an existing sandbox
make serving-deploy   # idempotent manifest apply, no forced restart or init_trino
make serving-check    # server-side dry-run; no changes and no new credentials
```

The dedicated admin kubeconfig defaults to
`/tmp/opencode/de-for-fun-serving/kubeconfig` (0600, outside git); override using
`SERVING_KUBECONFIG=/private/path/kubeconfig`. Keep it private and retain it outside
temporary storage if needed. Neither global kubeconfig nor current context is
changed. Every kubectl call specifies `--kubeconfig` and `--context k3d-sandbox`.
The allocated API port is read back from Docker: k3d 5.6.3 otherwise leaves
literal `:0` in the exported kubeconfig. Only the dedicated config is corrected.
Only the local default Docker socket and a script-owned sandbox with a matching
loopback API endpoint are accepted. An existing unowned cluster is never adopted.
Creation failures retain new resources (`--no-rollback`) for inspection; stop
and investigate rather than delete/retry blindly. A lost private kubeconfig
can be recovered with `umask 077; k3d kubeconfig get sandbox > /private/new-file`
after separately verifying local ownership; never print it.

Cluster image is the installed k3d default made explicit:
`rancher/k3s:v1.28.8-k3s1`. Lightdash remains **0.1575.0**, Trino **477**,
Postgres **16-alpine**, RustFS **1.0.6** (digest above), init BusyBox
**1.36.1**. These are existing version choices, not a security/support claim;
image digests must be recorded at runtime. The serving-only node does not mount
the repository or expose workload host ports. Traefik/ServiceLB are disabled.
This intentionally does not provision the Dagster hostPath/full pipeline.

## Credentials and persistence

First deployment generates independent high-entropy Postgres, S3 and
Lightdash keys in memory and sends one immutable Kubernetes Secret through
stdin. No credentials are printed, passed in argv, written to source/files, or
stored in a kubectl last-applied annotation. k3s secrets encryption is enabled.
The Secret is reused on later deployment; missing credentials with existing
deployments/PVCs or unexpected keys are a stop condition, not rotation approval.
Kubeconfig gives administrative secret access: this remains a local development
cluster, not a production security boundary.

Postgres (2Gi), RustFS (5Gi), Trino data/metastore (2Gi), and the empty Lightdash
data mount (2Gi) use local-path PVCs. Recreate strategies avoid overlapping
writers on updates. Trino data is owned by UID 1000, mode 0700, not world-writable.
Its native local filesystem root is explicitly `local.location=/data/trino`;
`local:///metastore` resolves under that PVC. Without an explicit root, Trino 477
uses a temporary directory even when the URI looks like an absolute host path.
After editing the Trino ConfigMap, explicitly restart only Trino to reload its
subPath-mounted configuration; ordinary repeated serving deploys do not force it.
Data survives pod replacement, **not cluster/PVC deletion or disk loss**.
local-path volumes normally have Delete reclaim policy: never use `make down`,
delete a PVC, prune Docker resources, or rebuild the cluster to troubleshoot.
These new volumes contain none of the old warehouse data. No old volume is
mounted, adopted or removed. Backups/recovery are a separate task.

The shared manifests now require `serving-credentials`, use ClusterIP, and no
longer embed weak development credentials. Legacy `make deploy`, `make trino`,
`make trino-init`, `make up` and `scripts/dbt_trino.sh` are **not** this workflow:
they can force restarts, map occupied/public ports or delete analytics data.
Pipeline manifests now share Secret references but are not deployed by these
targets. Host-side clients must receive credentials privately in environment
variables; their historical defaults do not match the Secret.
`src/bootstrap_storage.py` uses S3 bucket exists/create calls through the MinIO
SDK, not MinIO admin APIs. Serving does not run it or create `data-lakehouse`;
bucket creation/ingestion remain separate operations. Do not run destructive
`scripts/init_trino.sh` for readiness validation.

## Private access

Check that 8080/8081 are unowned first (`ss -ltnp`). Run each in a separate owned
terminal, or retain exact PIDs/logs if backgrounding:

```sh
kubectl --kubeconfig /tmp/opencode/de-for-fun-serving/kubeconfig \
  --context k3d-sandbox -n default port-forward --address 127.0.0.1 svc/lightdash 8080:8080
kubectl --kubeconfig /tmp/opencode/de-for-fun-serving/kubeconfig \
  --context k3d-sandbox -n default port-forward --address 127.0.0.1 svc/trino 8081:8081
```

Open <http://127.0.0.1:8080> (Lightdash) and
<http://127.0.0.1:8081/v1/info> (Trino runtime info). Internal warehouse endpoint
for a future approved Lightdash project is `trino:8081` over HTTP, **not** the
host loopback. Trino retains the declared no-auth local development behavior.
Lightdash's RudderStack analytics, Intercom and scheduler are explicitly disabled.
Startup probes allow initial metadata migrations/JVM startup without premature
liveness restarts; this does not bypass readiness. Trino startup/readiness use
its bundled `/usr/lib/trino/bin/health-check`, which checks `starting=false`;
HTTP 200 from `/v1/info` alone can precede catalog initialization.
Do not expose these services beyond loopback or use this as a multi-user host.

```sh
curl --noproxy '*' --connect-timeout 2 --max-time 4 http://127.0.0.1:8080/api/v1/health
curl --noproxy '*' --connect-timeout 2 --max-time 4 http://127.0.0.1:8081/v1/info
```

Stop only the forwards you own (Ctrl-C, or verify exact PID/argv then `kill PID`).
A pod replacement can end a forward; recheck ownership before restarting it.
Do not touch coordinator ports 4173/4174/3000/8085.

HTTP health and Ready pods prove service execution, not an existing user,
organization, project, warehouse release or query correctness. The owner must
complete account/login setup privately under separate approval. Do not invent
credentials or create projects automatically. Actual warehouse data, approved
project authentication, builds/queries, schema synchronization and content
publication remain separate gates; see [../lightdash/README.md](../lightdash/README.md).

## Bounded replacement acceptance

With explicit fixture approval, use a unique synthetic-only S3 bucket and Hive
schema, never `data-lakehouse`, `raw_arena`, `raw_podium` or `analytics`. Check:

1. Native RustFS readiness reports `ready=true`, version 1.0.6, no degraded reasons.
2. S3 bucket bootstrap/repeat, put/head/list/range/multipart/get.
3. Upload a three-row synthetic Parquet file through the SDK. Register only that
   external location and query it through actual Trino 477 (count 3, sum 60).
4. Trino Parquet CTAS into the same isolated bucket (count 3, sum 120).
5. Recreate RustFS and Trino pods, **not PVCs**; verify exact uploaded bytes,
   both table queries and persisted file-metastore registration.
6. Drop only the fixture tables/schema, delete only that fixture bucket's objects
   and bucket, and confirm absence. Stop temporary storage forwards. Retain an
   owned loopback 8081 forward only after readiness and an owner check.

Do not turn this into ingestion, source migration, a dbt build, a saved-snapshot
replacement, Lightdash schema/content publication or schedule activation.
Successful synthetic reads/writes establish this local S3/Trino path only,
not real-data correctness, HA, backup recovery or security certification.
