#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEST_MANIFEST="${SCRIPT_DIR}/test.yml"

SIM_NS="eda"
CTRL_NS="eda-system"
DEPLOY="cx-eda--leaf1a-sim"
LEAF_LABEL="cx-pod-name=leaf1a"
TOOLBOX_SELECTOR="eda.nokia.com/app=eda-toolbox"

log() {
  printf '[%s] %s\n' "$(date -Iseconds)" "$*"
}

apply_test_manifest() {
  etc apply -f "$1"
}

ensure_configmap() {
  log "publishing ceos if-wait helper"
  kubectl -n "$CTRL_NS" apply -f - <<'__CM__'
apiVersion: v1
kind: ConfigMap
metadata:
  name: ceos-if-wait
  namespace: eda-system
data:
  if-wait.sh: |
    #!/bin/bash
    set -euo pipefail

    log() {
      echo "$(date -Iseconds) [if-wait] $*"
    }

    IFACE="${MGMT_INTF:-eth0}"
    READY_FLAG="/run/ceos-if-wait.ready"

    log "waiting for interface ${IFACE}"
    for _ in $(seq 1 60); do
      if ip link show "$IFACE" >/dev/null 2>&1; then
        break
      fi
      sleep 1
    done

    get_pod_cidr() {
      ip -o -4 addr show "$IFACE" 2>/dev/null | awk '{print $4; exit}'
    }

    POD_CIDR="$(get_pod_cidr)"
    ATTEMPTS=0
    while [ -z "$POD_CIDR" ] && [ $ATTEMPTS -lt 30 ]; do
      sleep 1
      POD_CIDR="$(get_pod_cidr)"
      ATTEMPTS=$((ATTEMPTS+1))
    done

    if [ -n "$POD_CIDR" ]; then
      POD_IP="${POD_CIDR%/*}"
      POD_PREFIX="${POD_CIDR#*/}"
    else
      POD_IP="${POD_IP:-}"
      POD_PREFIX="${POD_PREFIX:-24}"
      POD_CIDR="${POD_IP}/${POD_PREFIX}"
    fi

    mapfile -t ORIG_ROUTES < <(ip route show table main)

    POD_GW="$(ip route show default 2>/dev/null | awk '/default/ {print $3; exit}')"
    if [ -z "$POD_GW" ]; then
      POD_GW="${POD_GATEWAY:-}"
    fi

    apply_routes() {
      if [ ${#ORIG_ROUTES[@]} -gt 0 ]; then
        for entry in "${ORIG_ROUTES[@]}"; do
          ip route replace $entry || true
        done
      fi
    }

    apply_net() {
      if [ -n "$POD_CIDR" ]; then
        log "ensuring ${IFACE} has ${POD_CIDR}"
        ip addr replace "$POD_CIDR" dev "$IFACE"
      fi
      sysctl -w "net.ipv4.conf.${IFACE}.arp_ignore=0" >/dev/null
      sysctl -w "net.ipv4.conf.${IFACE}.rp_filter=0" >/dev/null
      sysctl -w "net.ipv4.conf.${IFACE}.accept_local=1" >/dev/null
      apply_routes
    }

    apply_net
    touch "$READY_FLAG"

    while true; do
      sleep 5
      ip -o -4 addr show "$IFACE" | grep -q "$POD_CIDR" || apply_net
    done
__CM__
}

ensure_volume() {
  if ! kubectl get deployment "$DEPLOY" -n "$CTRL_NS" -o jsonpath='{range .spec.template.spec.volumes[*]}{.name} {end}' | tr ' ' '\n' | grep -Fxq "ceos-if-wait"; then
    kubectl patch deployment "$DEPLOY" -n "$CTRL_NS" --type=json -p '[{"op":"add","path":"/spec/template/spec/volumes/-","value":{"name":"ceos-if-wait","configMap":{"name":"ceos-if-wait","defaultMode":493}}}]'
  fi
}

ensure_volume_mount() {
  if ! kubectl get deployment "$DEPLOY" -n "$CTRL_NS" -o jsonpath='{range .spec.template.spec.containers[?(@.name=="leaf1a")].volumeMounts[*]}{.name} {end}' | tr ' ' '\n' | grep -Fxq "ceos-if-wait"; then
    kubectl patch deployment "$DEPLOY" -n "$CTRL_NS" --type=json -p '[{"op":"add","path":"/spec/template/spec/containers/0/volumeMounts/-","value":{"name":"ceos-if-wait","mountPath":"/mnt/flash/if-wait.sh","subPath":"if-wait.sh"}}]'
  fi
}

set_command() {
  kubectl patch deployment "$DEPLOY" -n "$CTRL_NS" --type=json -p '[{"op":"replace","path":"/spec/template/spec/containers/0/command","value":["bash","-c","rm -f /run/ceos-if-wait.ready; setsid /mnt/flash/if-wait.sh >/var/log/if-wait.log 2>&1 & while [ ! -f /run/ceos-if-wait.ready ]; do sleep 1; done; exec /sbin/init systemd.setenv=CEOS=1 systemd.setenv=EOS_PLATFORM=ceoslab systemd.setenv=container=docker systemd.setenv=ETBA=1 systemd.setenv=SKIP_ZEROTOUCH_BARRIER_IN_SYSDBINIT=1 systemd.setenv=INTFTYPE=eth systemd.setenv=MAPETH0=1 systemd.setenv=MGMT_INTF=eth0"]}]'
}

set_env() {
  kubectl set env deployment "$DEPLOY" -n "$CTRL_NS" --containers=leaf1a --overwrite \
    CEOS=1 EOS_PLATFORM=ceoslab container=docker ETBA=1 \
    SKIP_ZEROTOUCH_BARRIER_IN_SYSDBINIT=1 INTFTYPE=eth MAPETH0=1 MGMT_INTF=eth0 >/dev/null
}

patch_deployment() {
  log "ensuring ceos volume/mount/env/command"
  ensure_volume
  ensure_volume_mount
  set_command
  set_env
}

wait_for_leaf() {
  log "waiting for ${DEPLOY} rollout"
  kubectl rollout status deployment "$DEPLOY" -n "$CTRL_NS" --timeout=300s
  kubectl wait --for=condition=Ready pod -n "$CTRL_NS" -l "$LEAF_LABEL" --timeout=300s
}

configure_admin() {
  local leaf_pod
  leaf_pod="$(kubectl get pod -n "$CTRL_NS" -l "$LEAF_LABEL" -o jsonpath='{.items[0].metadata.name}')"
  log "configuring admin credentials on ${leaf_pod}"
  for _ in $(seq 1 15); do
    if kubectl exec -n "$CTRL_NS" "$leaf_pod" -c leaf1a -- bash -lc "FastCli -p 15 <<'__FCLI__'
enable
configure terminal
username admin privilege 15 secret admin
management ssh
end
write memory
__FCLI__
" >/dev/null; then
      return
    fi
    sleep 10
  done
  echo "Failed to configure admin via FastCli" >&2
  exit 1
}

ensure_sshpass() {
  local toolbox
  toolbox="$(kubectl get pod -n "$CTRL_NS" -l "$TOOLBOX_SELECTOR" -o jsonpath='{.items[0].metadata.name}')"
  log "ensuring sshpass present in ${toolbox}"
  if ! kubectl exec -n "$CTRL_NS" "$toolbox" -- sshpass -V >/dev/null 2>&1; then
    kubectl exec -n "$CTRL_NS" "$toolbox" -- bash -lc 'apt-get update && apt-get install -y sshpass >/tmp/sshpass.log && tail -n 20 /tmp/sshpass.log'
  fi
}

verify_ssh() {
  local toolbox leaf_ip attempt
  toolbox="$(kubectl get pod -n "$CTRL_NS" -l "$TOOLBOX_SELECTOR" -o jsonpath='{.items[0].metadata.name}')"
  leaf_ip="$(kubectl get simnode leaf1a -n "$SIM_NS" -o jsonpath='{.status.ipAddress}')"
  log "verifying ssh connectivity to ${leaf_ip} from ${toolbox}"
  for attempt in $(seq 1 20); do
    if kubectl exec -n "$CTRL_NS" "$toolbox" -- bash -lc "sshpass -p admin ssh -oStrictHostKeyChecking=no -oUserKnownHostsFile=/dev/null -oConnectTimeout=10 admin@${leaf_ip} 'show hostname'"; then
      return
    fi
    log "ssh attempt ${attempt} failed, retrying in 5s"
    sleep 5
  done
  echo "SSH never became reachable" >&2
  exit 1
}

main() {
  log "Applying ${TEST_MANIFEST} via etc"
  apply_test_manifest "$TEST_MANIFEST"
  ensure_configmap
  patch_deployment
  wait_for_leaf
  configure_admin
  ensure_sshpass
  verify_ssh
  log "leaf1a is reachable via SSH from eda-toolbox"
}

main "$@"
