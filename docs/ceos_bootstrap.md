# Bootstrapping Arista cEOS on EDA

This document explains why the `leaf1a` cEOS simnode does **not** boot out of the box in this environment and details every fix the `bootstrap_ceos.sh` helper applies so that SSH from `eda-toolbox` works reliably.

## 1. Why a bare `SimNode` fails

1. **No container command** – the Arista image ships with neither `ENTRYPOINT` nor `CMD`. Kubernetes refuses to create a container spec without a command, so the pod sticks in `CreateContainerError (no command specified)`.
2. **Missing containerlab runtime shims** – containerlab normally injects `bash -c '/mnt/flash/if-wait.sh ; exec /sbin/init ...'` and mounts `if-wait.sh`. The EDA operator simply runs the image, so EOS never starts (`/sbin/init` is never executed) and the helper script is absent.
3. **CNI routes disappear** – even if you force `/sbin/init`, EOS’s systemd units reset Linux networking during boot. The pod’s `/32` host route and default gateway (installed by the CNI) get replaced and ARP sysctls flip to restrictive defaults, so the node becomes unreachable from the cluster.
4. **No management credentials** – EOS has no configured user/SSH profile. After boot the SSH daemon prompts for credentials that do not exist, so the toolbox cannot log in.

## 2. Recreating containerlab’s entrypoint

The `bootstrap_ceos.sh` script patches the generated deployment to mimic containerlab:

```bash
bash -c 'rm -f /run/ceos-if-wait.ready; \
  setsid /mnt/flash/if-wait.sh >/var/log/if-wait.log 2>&1 & \
  while [ ! -f /run/ceos-if-wait.ready ]; do sleep 1; done; \
  exec /sbin/init systemd.setenv=CEOS=1 systemd.setenv=EOS_PLATFORM=ceoslab \
      systemd.setenv=container=docker systemd.setenv=ETBA=1 \
      systemd.setenv=SKIP_ZEROTOUCH_BARRIER_IN_SYSDBINIT=1 \
      systemd.setenv=INTFTYPE=eth systemd.setenv=MAPETH0=1 \
      systemd.setenv=MGMT_INTF=eth0'
```

* `systemd.setenv=…` is critical: systemd strips regular environment variables, so the only safe way to pass EOS tuning (CEOS=1, MAPETH0=1, SKIP_ZTP…) is through these arguments.
* The command must run **inside** the pod because only the cEOS container has the required `CAP_NET_ADMIN` privileges and access to `/mnt/flash`.

## 3. The `if-wait.sh` babysitter

A ConfigMap (`ceos-if-wait`) is mounted at `/mnt/flash/if-wait.sh`. The script:

1. Waits for the management interface (`MGMT_INTF`, default `eth0`) to appear.
2. Reads the CNI-provided address/prefix and the original route table, plus the default gateway.
3. Reapplies that state (address, default route, `/32` host route) after EOS touches networking, and relaxes sysctls (`arp_ignore=0`, `rp_filter=0`, `accept_local=1`).
4. Loops forever, re-enforcing the configuration every five seconds so later EOS services cannot revert it.

Without this babysitter, ARP replies never leave the pod (because EOS sets `arp_ignore=1`) and the default route disappears. The node keeps sending ARPs for the toolbox that never get answered, which is exactly what we observed before installing the helper.

## 4. Deployment patching sequence

Because the controller owns the pod template, we patch it after `etc apply -f test.yml` brings the `SimNode` up:

1. **Add ConfigMap volume** `ceos-if-wait` and mount it at `/mnt/flash/if-wait.sh` with mode `0755`.
2. **Replace container command** with the containerlab-style line shown above.
3. **Inject ceos env defaults** (`CEOS`, `MAPETH0`, `MGMT_INTF`, etc.) via `kubectl set env` so `FastCli`/systemd see the expected defaults.
4. **Restart deployment** (implicitly via spec change) and wait for rollout + pod readiness.

These steps must run after every `etc apply -f test.yml` because the operator recreates the deployment from the CR spec and discards our previous edits.

## 5. Post-boot configuration

Even after the pod keeps its management IP, SSH is still locked down. The script pushes a minimal config using `FastCli`:

```eos
configure terminal
username admin privilege 15 secret admin
management ssh
end
write memory
```

This ensures username/password authentication works and the SSH daemon listens on the default VRF. The config lives only as long as the deployment instance; deleting the `SimNode` wipes it, so the bootstrap script reapplies it every run.

## 6. Toolbox prerequisites

`eda-toolbox` is a minimal Debian image. We install `sshpass` (and incidentally its apt dependencies) inside the pod so the validation step can supply the password non-interactively. If the toolbox pod is recreated you must reinstall `sshpass`; the script checks for it and re-runs `apt-get` automatically.

## 7. Why it can’t be simpler

| Idea | Why it fails |
|------|---------------|
| Set `command` in `SimNode` spec | CRD does not expose command/args; operator always renders a plain container. |
| Use init containers or sidecars | Template is controlled by the operator; manual edits are overwritten when the CR reconciles. |
| Fix networking from the host | EOS runs privileged and rewrites routes/sysctls inside its namespace. Host-level tweaks are immediately undone. |
| Rely on default EOS behavior | Without `MAPETH0`/`SKIP_ZTP`/`MGMT_INTF` etc., EOS puts eth0 into its own mgmt VRF and waits for ZTP, delaying or preventing SSH. |
| Skip the babysitter | CNI `/32` host routes and the default gateway disappear as soon as EOS starts net services. The pod becomes invisible to the cluster even though `ip addr` still shows an address. |

In other words, we must recreate containerlab’s runtime glue *and* add the networking watchdog because nothing in the stock operator handles either requirement.

## 8. Running everything automatically

The helper encapsulates all of the above:

```bash
cd test
./bootstrap_ceos.sh
```

Steps executed:

1. `etc apply -f test.yml` (via `edactl` on the toolbox).
2. Apply/update the `ceos-if-wait` ConfigMap.
3. Ensure the deployment has the special command, env block, and volume mount.
4. Wait for rollout and configure the `admin` user + SSH.
5. Ensure `sshpass` exists inside `eda-toolbox`.
6. Perform `sshpass -p admin ssh ... 'show hostname'` to prove end-to-end connectivity.

Repeatable teardown/reprovision cycle:

```bash
etc delete -f test/test.yml    # from repo root
cd test && ./bootstrap_ceos.sh # reapply + patch + verify
```

Following these steps guarantees the cEOS management plane keeps the CNI-assigned IP, respects the default route, and accepts SSH from the toolbox pod, matching containerlab’s behavior as closely as possible in this environment.
