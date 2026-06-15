"""VMManager for the bare-qemu provider.

Subclasses :class:`ApptainerVMManager` and overrides only overlay creation
(host ``qemu-img`` instead of ``apptainer exec ... qemu-img``) and base-image
resolution (honors ``MACU_APPTAINER_BASE_IMAGE``, e.g. the MyPCBench qcow2). In
the MACU orchestrator path the overlay is pre-created by ``utils.vm_utils`` and
``get_vm_path`` is not used, but this keeps the provider usable standalone.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
import uuid

from desktop_env.providers.apptainer.manager import ApptainerVMManager

logger = logging.getLogger("desktopenv.providers.qemu.QemuVMManager")
logger.setLevel(logging.INFO)


class QemuVMManager(ApptainerVMManager):
    def _resolve_base_image(self, os_type: str) -> str:
        override = os.environ.get("MACU_APPTAINER_BASE_IMAGE")
        if override:
            if not os.path.exists(override):
                raise FileNotFoundError(f"MACU_APPTAINER_BASE_IMAGE not found: {override}")
            return os.path.abspath(override)
        return super()._resolve_base_image(os_type)

    def _create_overlay(self, base_path: str) -> str:
        os.makedirs(self.overlay_dir, exist_ok=True)
        overlay_name = f"overlay_{int(time.time())}_{uuid.uuid4().hex[:8]}.qcow2"
        overlay_path = os.path.join(self.overlay_dir, overlay_name)
        try:
            subprocess.run(
                [
                    "qemu-img", "create", "-f", "qcow2",
                    "-b", os.path.abspath(base_path), "-F", "qcow2", overlay_path,
                ],
                check=True,
                capture_output=True,
            )
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(
                f"Failed to create overlay {overlay_path}: {exc.stderr.decode(errors='ignore')}"
            )
        logger.info("Created qemu overlay %s (backing %s)", overlay_path, base_path)
        return overlay_path
