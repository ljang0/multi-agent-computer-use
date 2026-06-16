"""Bare-metal QEMU/KVM OSWorld provider (no apptainer, no docker).

This is the apptainer provider with the ``apptainer exec <sif>`` wrapper
stripped: ``qemu-system-x86_64`` and ``qemu-img`` run directly on the host. It
exists for hosts that have QEMU+KVM but cannot run apptainer (e.g. unprivileged
user namespaces disabled, no SIF image) -- which is exactly how MyPCBench's own
harness boots its VM.

It keeps everything that makes MACU's multi-agent loop work: per-subagent CoW
overlays, QMP state save/restore for branching, sidecar reconnect, and the same
port-allocation retry logic -- all inherited from :class:`ApptainerProvider`.
Only the three methods that shell out through apptainer are overridden to run on
the host: ``_launch_qemu``, ``_get_backing_file`` and ``_overlay_backing_dir``
(plus ``_check_runtime_available``).

UEFI firmware is taken from the host (``/usr/share/OVMF/``); override with
``MACU_OVMF_CODE`` / ``MACU_OVMF_VARS`` (``MYPCBENCH_OVMF_*`` accepted too).
"""

from __future__ import annotations

import json as _json
import logging
import os
import shutil
import subprocess
from typing import Optional

from desktop_env.providers.apptainer.provider import ApptainerProvider

logger = logging.getLogger("desktopenv.providers.qemu.QemuProvider")
logger.setLevel(logging.INFO)


# Common host locations for the split OVMF (UEFI) firmware. The OSWorld /
# MyPCBench qcow2 boots under UEFI (q35 + edk2), so SeaBIOS is not an option.
_OVMF_CODE_CANDIDATES = [
    "/usr/share/OVMF/OVMF_CODE_4M.fd",
    "/usr/share/OVMF/OVMF_CODE.fd",
    "/usr/share/edk2/ovmf/OVMF_CODE.fd",
    "/usr/share/edk2/x64/OVMF_CODE.4m.fd",
    "/usr/share/qemu/OVMF_CODE.fd",
]
_OVMF_VARS_CANDIDATES = [
    "/usr/share/OVMF/OVMF_VARS_4M.fd",
    "/usr/share/OVMF/OVMF_VARS.fd",
    "/usr/share/edk2/ovmf/OVMF_VARS.fd",
    "/usr/share/edk2/x64/OVMF_VARS.4m.fd",
    "/usr/share/qemu/OVMF_VARS.fd",
]


def _first_existing(paths: list[str]) -> Optional[str]:
    for p in paths:
        if p and os.path.exists(p):
            return p
    return None


def _discover_ovmf() -> tuple[str, str]:
    """Resolve (OVMF_CODE, OVMF_VARS) host paths, honoring env overrides."""
    code = (
        os.environ.get("MACU_OVMF_CODE")
        or os.environ.get("MYPCBENCH_OVMF_CODE")
        or _first_existing(_OVMF_CODE_CANDIDATES)
    )
    vars_ = (
        os.environ.get("MACU_OVMF_VARS")
        or os.environ.get("MYPCBENCH_OVMF_VARS")
        or _first_existing(_OVMF_VARS_CANDIDATES)
    )
    if not code or not vars_:
        raise FileNotFoundError(
            "Could not find OVMF UEFI firmware. Install the 'ovmf' package or set "
            "MACU_OVMF_CODE / MACU_OVMF_VARS to the split CODE/VARS firmware files."
        )
    return code, vars_


class QemuProvider(ApptainerProvider):
    """Run an OSWorld/MyPCBench VM via bare ``qemu-system-x86_64`` + KVM."""

    def __init__(self, region: Optional[str] = None):
        super().__init__(region=region)
        # No SIF needed; we run qemu directly on the host.
        self.sif_path = None  # type: ignore[assignment]
        self.qemu_name = os.environ.get("MACU_QEMU_NAME", "macu-qemu")
        # MyPCBench wants ~8 GB/VM; honor MACU_QEMU_* first, then the apptainer
        # knobs, then sensible defaults.
        self.ram_size = (
            os.environ.get("MACU_QEMU_RAM") or os.environ.get("OSWORLD_APPTAINER_RAM") or "8G"
        )
        self.cpu_cores = int(
            os.environ.get("MACU_QEMU_CPUS") or os.environ.get("OSWORLD_APPTAINER_CPUS") or "4"
        )

    def _check_runtime_available(self) -> None:
        if shutil.which("qemu-system-x86_64") is None:
            raise FileNotFoundError(
                "qemu-system-x86_64 not found on PATH. Install QEMU to use "
                "--provider_name qemu."
            )
        if not os.path.exists("/dev/kvm"):
            logger.warning("/dev/kvm not present; qemu will fall back to slow TCG emulation.")
        _discover_ovmf()  # raises if firmware is missing

    # ---- host-direct qemu-img info (override apptainer-exec versions) ----

    def _qemu_img_backing(self, qcow2_path: str) -> Optional[str]:
        qcow2_abs = os.path.abspath(qcow2_path)
        try:
            res = subprocess.run(
                ["qemu-img", "info", "--output=json", qcow2_abs],
                check=True,
                capture_output=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("qemu-img info failed for %s: %s", qcow2_path, exc)
            return None
        info = _json.loads(res.stdout.decode())
        backing = info.get("full-backing-filename") or info.get("backing-filename")
        if not backing:
            return None
        if not os.path.isabs(backing):
            backing = os.path.normpath(os.path.join(os.path.dirname(qcow2_abs), backing))
        return backing

    def _get_backing_file(self, qcow2_path: str) -> Optional[str]:
        return self._qemu_img_backing(qcow2_path)

    def _overlay_backing_dir(self, overlay_path: str) -> Optional[str]:
        backing = self._qemu_img_backing(overlay_path)
        return os.path.dirname(backing) if backing else None

    # ---- host-direct launch (override apptainer-wrapped version) ----

    def _launch_qemu(
        self,
        path_to_vm: str,
        vnc_display: int,
        incoming_state: Optional[str] = None,
    ) -> None:
        hostfwd_parts = [
            f"hostfwd=tcp:127.0.0.1:{self.server_port}-:5000",
            f"hostfwd=tcp:127.0.0.1:{self.chromium_port}-:9222",
            f"hostfwd=tcp:127.0.0.1:{self.vlc_port}-:8080",
        ]
        netdev = "user,id=net0," + ",".join(hostfwd_parts)

        # Per-instance writable copy of the host OVMF firmware (CODE is RO but we
        # copy both for a self-contained instance dir; VARS must be writable).
        ovmf_code_src, ovmf_vars_src = _discover_ovmf()
        code_dst = os.path.join(self.instance_dir, "OVMF_CODE.fd")
        vars_dst = os.path.join(self.instance_dir, "OVMF_VARS.fd")
        shutil.copyfile(ovmf_code_src, code_dst)
        shutil.copyfile(ovmf_vars_src, vars_dst)
        os.chmod(code_dst, 0o644)
        os.chmod(vars_dst, 0o644)

        # Boot an existing overlay in-place; otherwise wrap the base image in a
        # fresh per-instance overlay (back-compat path).
        path_to_vm_abs = os.path.abspath(path_to_vm)
        if self._get_backing_file(path_to_vm_abs) is not None:
            self.boot_overlay = path_to_vm_abs
            logger.info("Reusing existing overlay %s in-place", self.boot_overlay)
        else:
            self.boot_overlay = os.path.join(self.instance_dir, "boot.qcow2")
            logger.info(
                "Creating per-instance overlay %s on top of base %s",
                self.boot_overlay,
                path_to_vm_abs,
            )
            subprocess.run(
                [
                    "qemu-img", "create", "-f", "qcow2",
                    "-b", path_to_vm_abs, "-F", "qcow2", self.boot_overlay,
                ],
                check=True,
                capture_output=True,
            )

        qemu_argv = [
            "qemu-system-x86_64",
            "-name", self.qemu_name,
            "-machine",
            "type=q35,smm=off,graphics=off,vmport=off,dump-guest-core=off,hpet=off,accel=kvm:tcg",
            "-cpu", "host,kvm=on,l3-cache=on,+hypervisor,migratable=on",
            "-enable-kvm",
            "-global", "kvm-pit.lost_tick_policy=discard",
            "-smp", f"{self.cpu_cores},sockets=1,cores={self.cpu_cores},threads=1",
            "-m", self.ram_size,
            "-drive", f"if=pflash,format=raw,readonly=on,file={code_dst}",
            "-drive", f"if=pflash,format=raw,file={vars_dst}",
            # MyPCBench's image is built for a virtio root disk; its reference
            # launcher (agent-harness/env.py) boots virtio-blk with cache=unsafe.
            # Match it instead of the apptainer provider's inherited -hda (IDE),
            # which is slower and a different device model than the image expects.
            "-drive", f"file={self.boot_overlay},format=qcow2,if=virtio,cache=unsafe,aio=threads",
            "-netdev", netdev,
            "-device", "virtio-net-pci,netdev=net0",
            "-device", "qemu-xhci,id=xhci",
            "-device", "usb-tablet",
            # Match agent-harness/env.py's display adapter for render parity.
            "-vga", "virtio",
            "-display", "none",
            "-vnc", f"127.0.0.1:{vnc_display}",
            "-qmp", f"unix:{self.instance_dir}/qmp.sock,server,nowait",
            "-serial", f"file:{self.instance_dir}/serial.log",
            "-pidfile", f"{self.instance_dir}/qemu.pid",
        ]
        if incoming_state:
            qemu_argv.extend(["-incoming", f"exec:cat < {incoming_state}"])

        log_path = os.path.join(self.instance_dir, "qemu.log")
        logger.info("Launching bare qemu: %s", " ".join(qemu_argv))
        log_fh = open(log_path, "w")
        self.process = subprocess.Popen(
            qemu_argv,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
