"""Local serving-only lifecycle. Never imports warehouse data or publishes schemas."""

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CONTEXT = "k3d-sandbox"
OWNER = "de-for-fun-serving"
FILES = ("duckdb-storage", "postgres", "rustfs", "trino", "lightdash")
KEYS = {"POSTGRES_PASSWORD", "PGCONNECTIONURI", "LIGHTDASH_SECRET",
        "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"}


def run(*args, **kwargs):
    kwargs.setdefault("timeout", 660)  # Outer bound includes the longest 600s rollout.
    return subprocess.run(args, check=True, text=True, **kwargs)


def output(*args):
    return run(*args, capture_output=True).stdout


def local_docker():
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise ValueError("Unset Docker endpoint overrides; only the local default daemon is allowed")
    endpoint = output("docker", "context", "inspect", "--format",
                      "{{.Endpoints.docker.Host}}").strip()
    if endpoint != "unix:///var/run/docker.sock":
        raise ValueError("Expected local Docker daemon unix:///var/run/docker.sock")


def create(kubeconfig):
    local_docker()
    clusters = json.loads(output("k3d", "cluster", "list", "-o", "json"))
    if any(cluster["name"] == "sandbox" for cluster in clusters):
        raise ValueError("sandbox exists; refusing to adopt, delete or recreate it")
    # Reserve the private file before creating resources; never overwrite a config.
    kubeconfig.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(kubeconfig, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        run("k3d", "cluster", "create", "sandbox",
            "--image", "rancher/k3s:v1.28.8-k3s1",
            "--api-port", "127.0.0.1:0",
            "--kubeconfig-update-default=false", "--kubeconfig-switch-context=false",
            "--runtime-label", f"de-for-fun.owner={OWNER}@server:0",
            "--k3s-arg", "--disable=traefik,servicelb@server:0",
            "--k3s-arg", "--secrets-encryption@server:0",
            "--no-rollback", "--timeout", "180s")
        # k3d output contains admin credentials: only write it to the private file.
        stream.write(output("k3d", "kubeconfig", "get", "sandbox"))
    # k3d 5.6.3 retains literal :0 in kubeconfig when Docker allocates a port.
    kubectl(kubeconfig, "config", "set-cluster", CONTEXT, "--server", loopback_endpoint())
    print(f"Private kubeconfig: {kubeconfig}; global context unchanged")


def kubectl(kubeconfig, *args, **kwargs):
    return run("kubectl", "--kubeconfig", str(kubeconfig), "--context", CONTEXT,
               "--namespace", "default", "--request-timeout=30s", *args, **kwargs)


def loopback_endpoint():
    binding = json.loads(output("docker", "inspect", "k3d-sandbox-serverlb",
                                "--format", "{{json .NetworkSettings.Ports}}"))["6443/tcp"]
    if len(binding) != 1 or binding[0]["HostIp"] != "127.0.0.1":
        raise ValueError("Cluster API must be bound only to loopback")
    return "https://127.0.0.1:" + binding[0]["HostPort"]


def verify_target(kubeconfig):
    local_docker()
    if kubeconfig.is_symlink() or not kubeconfig.is_file() or kubeconfig.stat().st_mode & 0o077:
        raise ValueError("Kubeconfig must be a private regular file (mode 0600)")
    owner = output("docker", "inspect", "k3d-sandbox-server-0", "--format",
                   '{{index .Config.Labels "de-for-fun.owner"}}').strip()
    if owner != OWNER:
        raise ValueError("Refusing an unowned sandbox cluster")
    expected = loopback_endpoint()
    config = json.loads(kubectl(kubeconfig, "config", "view", "--minify", "-o", "json",
                               capture_output=True).stdout)
    if config["clusters"][0]["cluster"]["server"] != expected:
        raise ValueError("Kubeconfig endpoint does not match the owned local cluster")
    kubectl(kubeconfig, "wait", "--for=condition=Ready", "node", "--all", "--timeout=120s")


def credentials():
    password = secrets.token_hex(32)
    return {
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"name": "serving-credentials", "namespace": "default",
                     "labels": {"app.kubernetes.io/managed-by": OWNER}},
        "type": "Opaque", "immutable": True,
        "stringData": {
            "POSTGRES_PASSWORD": password,
            "PGCONNECTIONURI": f"postgresql://postgres:{password}@postgres:5432/metadata",
            "LIGHTDASH_SECRET": secrets.token_hex(32),
            "MINIO_ROOT_USER": secrets.token_hex(12),
            "MINIO_ROOT_PASSWORD": secrets.token_hex(32),
        },
    }


def ensure_secret(kubeconfig, dry_run):
    # List key names only, never fetch/log existing secret values.
    template = '{{range $key, $value := .data}}{{$key}}{{"\\n"}}{{end}}'
    result = kubectl(kubeconfig, "get", "secret", "serving-credentials",
                     "--ignore-not-found", "-o", f"go-template={template}",
                     capture_output=True).stdout
    if result:
        if set(result.splitlines()) != KEYS:
            raise ValueError("Existing serving-credentials has unexpected keys; refusing rotation")
        return
    if dry_run:
        raise ValueError("Deploy once to generate credentials before server dry-run validation")
    existing = json.loads(kubectl(
        kubeconfig, "get", "deployment,pvc", "-o", "json", capture_output=True).stdout)
    if existing["items"]:
        raise ValueError("Resources exist without serving-credentials; refusing new credentials")
    # stdin is private; no literals in argv, logs, files or last-applied annotation.
    kubectl(kubeconfig, "create", "-f", "-", input=json.dumps(credentials()),
            capture_output=True)
    print("Created immutable serving-credentials (values suppressed)")


def deploy(kubeconfig, dry_run=False):
    verify_target(kubeconfig)
    ensure_secret(kubeconfig, dry_run)
    for name in FILES:
        args = ["apply", "-f", str(ROOT / "k3s" / f"{name}.yaml")]
        if dry_run:
            args.append("--dry-run=server")
        kubectl(kubeconfig, *args)
    if not dry_run:
        for name in ("postgres", "rustfs", "trino", "lightdash"):
            kubectl(kubeconfig, "rollout", "status", f"deployment/{name}", "--timeout=600s")
        kubectl(kubeconfig, "get", "pods,svc,pvc", "-o", "wide")
    print("Serving manifests checked" if dry_run else "Serving stack ready; no warehouse bootstrap run")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "deploy", "check"))
    parser.add_argument("--kubeconfig", type=Path, required=True,
                        help="Dedicated private file, outside the repository; never default config")
    args = parser.parse_args()
    kubeconfig = args.kubeconfig.absolute()
    if kubeconfig.is_relative_to(ROOT):
        parser.error("Keep admin kubeconfig outside the repository")
    try:
        if args.action == "create":
            create(kubeconfig)
        else:
            deploy(kubeconfig, dry_run=args.action == "check")
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        # Do not print subprocess stdout/stderr: a failed Secret create may contain secrets.
        parser.exit(1, f"Stopped safely: {type(error).__name__}: {error}\n")


if __name__ == "__main__":
    main()
