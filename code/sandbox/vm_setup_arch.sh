#!/usr/bin/env bash
set -euo pipefail

# Risk-Aware Sandbox Scheduling - clean Arch Linux VM bootstrap
#
# Run as root:
#   sudo bash vm_setup_arch.sh
#
# Optional:
#   REPO_URL=... REPO_DIR=... KATA_VERSION=... BENCH_QUICK=1 sudo -E bash vm_setup_arch.sh
#
# Installs Docker Engine + Compose, gVisor (runsc), Kata Containers
# (runtime-rs), verifies KVM, builds the images, and runs:
#   preflight -> calibrate -> bench -> summarize

if [[ "${EUID}" -ne 0 ]]; then
    if command -v sudo >/dev/null 2>&1; then
        exec sudo -E bash "$0" "$@"
    fi
    echo "ERROR: run this script as root (sudo bash $0)" >&2
    exit 1
fi

TARGET_USER="${SUDO_USER:-root}"
REPO_URL="${REPO_URL:-https://github.com/D-e-x-t-er-0/paper.git}"
REPO_DIR="${REPO_DIR:-/opt/risk-aware-sandbox}"
KATA_VERSION="${KATA_VERSION:-}"
BENCH_QUICK="${BENCH_QUICK:-0}"

log() { printf '\n\033[1;36m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

log "Updating Arch Linux and installing packages"
pacman -Syu --noconfirm
pacman -S --needed --noconfirm \
    ca-certificates curl gnupg jq git make tar zstd \
    docker docker-compose docker-buildx \
    qemu-system-x86 qemu-img

log "Checking KVM and nested virtualisation"
if ! grep -Eq '(vmx|svm)' /proc/cpuinfo; then
    die "CPU virtualisation extensions (vmx/svm) are not exposed. Enable nested virtualisation on the host."
fi

modprobe kvm_intel 2>/dev/null || modprobe kvm_amd 2>/dev/null || true
[[ -c /dev/kvm ]] || die "Kata Containers requires /dev/kvm. Enable nested virtualisation (host-passthrough / nested=1) and rerun."

modprobe vhost_vsock 2>/dev/null || true
modprobe vhost_net 2>/dev/null || true
printf 'vhost_vsock\nvhost_net\n' > /etc/modules-load.d/kata-containers.conf
systemd-detect-virt || true
ls -l /dev/kvm

log "Enabling Docker"
systemctl enable --now docker
usermod -aG docker "${TARGET_USER}" || true

# Arch's docker-compose package normally installs the CLI plugin under
# /usr/lib/docker/cli-plugins. Add a fallback for older layouts.
if ! docker compose version >/dev/null 2>&1; then
    install -d /usr/local/lib/docker/cli-plugins
    ln -sf /usr/bin/docker-compose /usr/local/lib/docker/cli-plugins/docker-compose
fi
docker version
docker compose version

log "Installing gVisor (runsc)"
(
    set -e
    cd /tmp
    ARCH="$(uname -m)"
    BASE="https://storage.googleapis.com/gvisor/releases/release/latest/${ARCH}"
    curl -fLO "${BASE}/gvisor.tar.zst"
    curl -fLO "${BASE}/gvisor.tar.zst.sha512"
    sha512sum -c gvisor.tar.zst.sha512
    tar --zstd -xf gvisor.tar.zst -C /usr/local/bin
    rm -f gvisor.tar.zst gvisor.tar.zst.sha512
)
/usr/local/bin/runsc install

log "Installing Kata Containers runtime-rs"
if [[ -z "${KATA_VERSION}" ]]; then
    KATA_VERSION="$(curl -fsSL \
        https://api.github.com/repos/kata-containers/kata-containers/releases/latest \
        | jq -r .tag_name)"
fi
[[ -n "${KATA_VERSION}" && "${KATA_VERSION}" != "null" ]] \
    || die "Could not determine the latest Kata release; set KATA_VERSION explicitly."

case "$(uname -m)" in
    x86_64) KATA_ARCH=amd64 ;;
    aarch64) KATA_ARCH=arm64 ;;
    *) die "Unsupported architecture: $(uname -m)" ;;
esac

KATA_TARBALL="/tmp/kata-static-${KATA_VERSION}-${KATA_ARCH}.tar.zst"
KATA_URL="https://github.com/kata-containers/kata-containers/releases/download/${KATA_VERSION}/kata-static-${KATA_VERSION}-${KATA_ARCH}.tar.zst"

log "Downloading Kata ${KATA_VERSION} (${KATA_ARCH})"
curl -fL --retry 3 -o "${KATA_TARBALL}" "${KATA_URL}"
tar --zstd -xf "${KATA_TARBALL}" -C /
rm -f "${KATA_TARBALL}"

KATA_SHIM="/opt/kata/runtime-rs/bin/containerd-shim-kata-v2"
KATA_CONFIG="/opt/kata/share/defaults/kata-containers/runtime-rs/configuration-qemu-runtime-rs.toml"

[[ -x "${KATA_SHIM}" ]] || die "Kata shim not found at ${KATA_SHIM}"
if [[ ! -f "${KATA_CONFIG}" ]]; then
    KATA_CONFIG="$(find /opt/kata/share/defaults/kata-containers \
        -name 'configuration-qemu-runtime-rs.toml' | head -n 1)"
fi
[[ -f "${KATA_CONFIG}" ]] || die "Kata QEMU configuration not found"

log "Registering Kata as Docker runtime 'kata-runtime'"
[ -s /etc/docker/daemon.json ] || echo '{}' > /etc/docker/daemon.json

jq --arg shim "${KATA_SHIM}" --arg cfg "${KATA_CONFIG}" '
  .runtimes = (.runtimes // {}) |
  .runtimes["kata-runtime"] = {
    "runtimeType": $shim,
    "options": {"ConfigPath": $cfg}
  }
' /etc/docker/daemon.json > /tmp/daemon.json
mv /tmp/daemon.json /etc/docker/daemon.json

systemctl restart docker

log "Verifying all three runtimes"
docker info --format '{{json .Runtimes}}'
docker run --rm --runtime=runsc alpine true
timeout 300 docker run --rm --runtime=kata-runtime alpine true

log "Locating repository"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -d "${SCRIPT_DIR}/../.git" && -d "${SCRIPT_DIR}/../sandbox" ]]; then
    REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
    log "Using existing repository: ${REPO_DIR}"
elif [[ -d "${REPO_DIR}/.git" ]]; then
    log "Updating repository: ${REPO_DIR}"
    git -C "${REPO_DIR}" pull --ff-only
else
    log "Cloning ${REPO_URL} -> ${REPO_DIR}"
    mkdir -p "$(dirname "${REPO_DIR}")"
    git clone "${REPO_URL}" "${REPO_DIR}"
fi

cd "${REPO_DIR}/sandbox"

log "Building images"
make images
make build
make preflight

log "Starting the stack"
make up

log "Waiting for spawner readiness"
for _ in $(seq 1 60); do
    if curl -fsS http://127.0.0.1:8080/readyz >/dev/null 2>&1; then
        break
    fi
    sleep 2
done
curl -fsS http://127.0.0.1:8080/readyz
curl -fsS http://127.0.0.1:8080/v1/logs || true

log "Calibrating real runtimes"
make calibrate

log "Running benchmarks"
if [[ "${BENCH_QUICK}" == "1" ]]; then
    make bench-quick
else
    make bench
fi
make summarize

log "Finished"
echo "Repository : ${REPO_DIR}"
echo "Results    : ${REPO_DIR}/sandbox/results"
echo "Benchmarks : ${REPO_DIR}/sandbox/results/Benchmarks"
echo "Logs       : ${REPO_DIR}/sandbox/logs"

echo
echo "===== Benchmark summary ====="
sed -n '1,160p' "${REPO_DIR}/sandbox/results/Benchmarks" || true

chown -R "${TARGET_USER}" "${REPO_DIR}" 2>/dev/null || true
