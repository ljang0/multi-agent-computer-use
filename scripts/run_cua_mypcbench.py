#!/usr/bin/env python3
"""MACU CUA subprocess runner for the MyPCBench environment.

This is the MyPCBench analogue of ``scripts/run_cua.py``. The MACU orchestrator
launches one of these per subtask. Instead of OSWorld's ``DesktopEnv`` +
pyautogui-only agents, it drives **MyPCBench's own** ``MyPCBenchEnv`` (QEMU
backend) and **MyPCBench's bash+cua agent** (e.g. ``qwen_cuabash``) with MyPCBench's
prompts — so the action space and prompts are exactly MyPCBench's.

It honors the result-readback contract the MACU runtime expects:
- writes ``traj.jsonl`` (incrementally) under ``--result-dir`` with one row per
  step: ``step_num``, ``action_timestamp``, ``action``, ``response``,
  ``model_usage``, ``reward``, ``done``, ``info``, ``screenshot_file``.
  (``utils/utils.py:extract_cua_result_from_dir`` /
  ``extract_latest_screenshot_from_dir`` read these.)
- saves screenshots ``step_<N>_<ts>.png`` next to ``traj.jsonl``.
- writes ``vm_info.json`` ``{"vm_path": ...}`` so the orchestrator can log the
  VM (``utils/vm_utils.py:read_vm_info_from_dir``).

Evaluation is NOT done here — MACU scores the merged trajectory offline with the
MyPCBench rubric judge (``scripts/mypcbench/run_eval.py``). We therefore never
call ``env.evaluate()``.

Each parallel worker gets a unique ``--container-name`` (→ unique QEMU overlay +
pid) and a unique host port range (``--host-api-port`` / ``--host-vnc-port`` /
``--app-port-base``) so concurrent VMs do not collide.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import traceback
from datetime import datetime
from pathlib import Path

from filelock import FileLock

# Required config, supplied via env or CLI flag (no hardcoded personal paths).
# The runner makes a CoW overlay off the read-only base qcow2.
DEFAULT_HARNESS = os.environ.get("MYPCBENCH_HARNESS")
DEFAULT_QCOW2 = os.environ.get("MYPCBENCH_QCOW2")
# Container ports MyPCBench forwards: Control API 5000, VNC 5901, apps 3001-3018.
APP_CONTAINER_PORTS = list(range(3001, 3019))


def _timestamp() -> str:
    """MyPCBench-style action timestamp: YYYYMMDD@HHMMSSffffff."""
    return datetime.now().strftime("%Y%m%d@%H%M%S%f")


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--task-json", required=True,
                    help="MACU task.json: a one-item list [{task_id, confirmed_task}].")
    ap.add_argument("--result-dir", required=True,
                    help="Directory to write traj.jsonl + screenshots into.")
    ap.add_argument("--agent-type", default="qwen_cuabash",
                    help="MyPCBench agent type (qwen_cuabash | claude_cuabash | openai_cuabash ...).")
    ap.add_argument("--model", default="qwen35-vl")
    ap.add_argument("--max-steps", type=int, default=60)
    ap.add_argument("--sleep-after-execution", type=float, default=2.0)
    # The orchestrator builds this subprocess's argv explicitly, so this cannot be
    # passed through run_macu's `--` passthrough; it is env-configurable instead.
    # It must scale with --max-steps: a Qwen3.5 GUI step costs ~23s, so the 1800s
    # default silently truncates any run budgeted past ~75 steps.
    ap.add_argument("--task-time-limit", type=float,
                    default=float(os.environ.get("MYPCBENCH_TASK_TIME_LIMIT", 1800.0)),
                    help="Wall-clock seconds for the predict/step loop (after boot). "
                         "Defaults to $MYPCBENCH_TASK_TIME_LIMIT, else 1800.")
    ap.add_argument("--qcow2-path", default=DEFAULT_QCOW2, required=DEFAULT_QCOW2 is None,
                    help="Base qcow2 image (or set $MYPCBENCH_QCOW2).")
    ap.add_argument("--screen-width", type=int, default=1280)
    ap.add_argument("--screen-height", type=int, default=800)
    ap.add_argument("--client-password", default="password")
    ap.add_argument("--headless", action="store_true", default=True)
    ap.add_argument("--container-name", default=None,
                    help="Unique per worker (defaults to the result-dir's parent name).")
    ap.add_argument("--host-api-port", type=int, default=None)
    ap.add_argument("--host-vnc-port", type=int, default=None)
    ap.add_argument("--host-ssh-port", type=int, default=None)
    ap.add_argument("--app-port-base", type=int, default=None,
                    help="Host base for the 18 app ports; app cp maps to base+(cp-3001).")
    ap.add_argument("--vm-info-path", default=None)
    ap.add_argument("--mypcbench-harness", default=DEFAULT_HARNESS,
                    required=DEFAULT_HARNESS is None,
                    help="MyPCBench agent-harness checkout (or set $MYPCBENCH_HARNESS).")
    # Accepted for MACU compatibility; live followup is a no-op in this runner.
    ap.add_argument("--enable-manager-followup", action="store_true", default=False)
    return ap.parse_args()


def _load_instruction(task_json: Path) -> tuple[str, str]:
    data = json.loads(task_json.read_text(encoding="utf-8"))
    item = data[0] if isinstance(data, list) else data
    task_id = item.get("task_id") or item.get("id") or "task"
    instruction = item.get("confirmed_task") or item.get("instruction") or ""
    if not instruction:
        raise SystemExit(f"No instruction/confirmed_task in {task_json}")
    return task_id, instruction


def _port_free(p: int) -> bool:
    """True if host TCP port *p* is bindable right now."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("0.0.0.0", p))
        return True
    except OSError:
        return False
    finally:
        s.close()


# Each VM needs a contiguous block of host ports: API, VNC, SSH, + one per app.
# A node-local atomic counter gives concurrent workers disjoint STARTING blocks;
# we then probe EVERY port in the candidate block and advance past any block with
# a squatter (shared compute nodes often have unrelated listeners). The range
# stays BELOW the OS ephemeral range (32768+) so transient outbound sockets don't
# land on our forwards.
_PORTS_PER_VM = 3 + 18  # api + vnc + ssh + 18 app ports
_PORT_BLOCK = 24        # >= _PORTS_PER_VM, with headroom
_PORT_RANGE_LO = 20000
_PORT_RANGE_HI = 32000


def _block_free(base: int) -> bool:
    return all(_port_free(base + off) for off in range(_PORTS_PER_VM))


def _alloc_port_base() -> int:
    """Reserve a fully-free, disjoint port block (node-local atomic counter)."""
    lock_path = Path(os.environ.get("MYPCBENCH_PORT_LOCK",
                                    "/tmp/mypcbench-port-alloc.lock"))
    counter = Path(os.environ.get("MYPCBENCH_PORT_COUNTER",
                                  "/tmp/mypcbench-port-counter"))
    slots = (_PORT_RANGE_HI - _PORT_RANGE_LO) // _PORT_BLOCK
    with FileLock(str(lock_path), timeout=120):
        try:
            idx = int(counter.read_text().strip())
        except (OSError, ValueError):
            idx = 0
        for _ in range(slots):
            base = _PORT_RANGE_LO + (idx % slots) * _PORT_BLOCK
            idx += 1
            counter.write_text(str(idx))
            if _block_free(base):
                return base
        raise RuntimeError("No free host-port block in range for MyPCBench VM")


def _set_port_env(args: argparse.Namespace) -> None:
    """Pin MyPCBench's QEMU host-side ports so parallel workers don't collide.

    Allocates a disjoint contiguous block per VM: API, VNC, SSH, then one per app
    port. Allocating SSH is essential — MyPCBench's env.py defaults the SSH
    forward to host 2222, which collides when a node runs more than one VM.
    Explicit flags override the corresponding port.
    """
    base = _alloc_port_base()
    api = args.host_api_port if args.host_api_port is not None else base
    vnc = args.host_vnc_port if args.host_vnc_port is not None else base + 1
    ssh = args.host_ssh_port if args.host_ssh_port is not None else base + 2
    if args.app_port_base is not None:
        app_ports = {cp: args.app_port_base + (cp - 3001) for cp in APP_CONTAINER_PORTS}
    else:
        app_ports = {cp: base + 3 + i for i, cp in enumerate(APP_CONTAINER_PORTS)}

    os.environ["MYPCBENCH_HOST_API_PORT"] = str(api)
    os.environ["MYPCBENCH_HOST_VNC_PORT"] = str(vnc)
    os.environ["MYPCBENCH_HOST_SSH_PORT"] = str(ssh)
    for cp in APP_CONTAINER_PORTS:
        os.environ[f"MYPCBENCH_HOST_APP_PORT_{cp}"] = str(app_ports[cp])


def _extract_usage(agent) -> dict:
    """Best-effort per-call token usage from the agent (varies by impl)."""
    for attr in ("last_usage", "usage"):
        u = getattr(agent, attr, None)
        if u:
            if isinstance(u, dict):
                return u
            return {
                "prompt_tokens": getattr(u, "prompt_tokens", 0),
                "completion_tokens": getattr(u, "completion_tokens", 0),
            }
    return {}


def main() -> int:
    args = parse_args()
    # The orchestrator terminates this subprocess with SIGTERM on subtask timeout
    # / cancel / whole-run teardown. A bare SIGTERM's default disposition skips
    # `finally` blocks, so the `finally: env.close()` below (which stops QEMU)
    # would never run — leaking the VM, its host-port block and overlay disk.
    # Convert SIGTERM into SystemExit so the cleanup path executes.
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    result_dir = Path(args.result_dir)
    result_dir.mkdir(parents=True, exist_ok=True)
    traj_path = result_dir / "traj.jsonl"
    # Truncate any stale trajectory so live step-count polling is accurate.
    traj_path.write_text("", encoding="utf-8")

    task_json = Path(args.task_json)
    task_id, instruction = _load_instruction(task_json)

    container_name = args.container_name or (
        result_dir.parent.name or result_dir.name or "mypcbench-agent")
    # QEMU overlay/pid are keyed on container_name; keep it filesystem-safe + unique.
    container_name = "".join(c if c.isalnum() or c in "-_" else "-" for c in container_name)

    os.environ.setdefault("MYPCBENCH_QCOW2", args.qcow2_path)

    # Import MyPCBench's harness (env + agents + prompts) from its checkout.
    harness = str(Path(args.mypcbench_harness).resolve())
    if harness not in sys.path:
        sys.path.insert(0, harness)

    from env import MyPCBenchEnv  # type: ignore
    from run_mypcbench import get_agent  # type: ignore

    screen_size = (args.screen_width, args.screen_height)

    def _boot_with_retry(max_tries: int = 4):
        """Create env+agent and reset, re-allocating ports on a host-fwd clash.

        Despite probing whole blocks, a shared node can grab one of our ports in
        the window before QEMU binds. On that specific failure we pick a fresh
        block and retry rather than failing the task.
        """
        last_exc = None
        for attempt in range(max_tries):
            _set_port_env(args)  # fresh disjoint port block each attempt
            env = MyPCBenchEnv(
                container_name=container_name,
                screen_size=screen_size,
                headless=args.headless,
                client_password=args.client_password,
                backend="qemu",
                qcow2_path=args.qcow2_path,
            )
            agent = get_agent(
                args.agent_type, args.model, screen_size, args.client_password, env=env,
            )
            if hasattr(agent, "reset"):
                agent.reset()
            try:
                obs = env.reset(task_config={"id": task_id, "instruction": instruction})
                return env, agent, obs
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                try:
                    env.close()
                except Exception:  # noqa: BLE001
                    pass
                if ("host forwarding" in msg or "QEMU exited immediately" in msg) \
                        and attempt < max_tries - 1:
                    last_exc = exc
                    print(f"[run_cua_mypcbench] boot attempt {attempt + 1} hit a port "
                          f"clash; retrying with a fresh block", file=sys.stderr)
                    continue
                raise
        raise last_exc  # pragma: no cover

    def _write_vm_info() -> None:
        if not args.vm_info_path:
            return
        vm_path = getattr(env, "_overlay_path", None) or args.qcow2_path
        info = {
            "vm_path": vm_path,
            "provider": "mypcbench-qemu",
            "container_name": container_name,
            "host_api_port": getattr(env, "_host_api_port", None),
            "host_vnc_port": getattr(env, "_host_vnc_port", None),
        }
        try:
            Path(args.vm_info_path).write_text(json.dumps(info, indent=2), encoding="utf-8")
        except OSError as exc:
            print(f"[run_cua_mypcbench] failed to write vm_info: {exc}", file=sys.stderr)

    step_num = 0
    exit_code = 0
    env = None
    agent = None
    try:
        env, agent, obs = _boot_with_retry()
        _write_vm_info()

        from time import monotonic
        loop_start = monotonic()
        done = False
        consecutive_empty = 0
        consecutive_api_errors = 0
        while step_num < args.max_steps and not done:
            if monotonic() - loop_start > args.task_time_limit:
                print(f"[run_cua_mypcbench] {task_id}: wall-clock limit "
                      f"{args.task_time_limit}s hit at step {step_num}", file=sys.stderr)
                break
            response, actions = agent.predict(instruction, obs)
            if not actions:
                # A bash/editor tool was used: the agent ran it internally
                # (staging output for the next turn — qwen_cuabash sets
                # `_pending_bash_result`) and returned no GUI action. This is
                # NOT terminal — re-predict so the agent continues with the tool
                # result in context. Mirrors fresh run_mypcbench.py's loop
                # (messages/pending_items), incl. its consecutive-API-error
                # short-circuit so one bad request doesn't burn every step.
                resp_str = response if isinstance(response, str) else str(response)
                if resp_str.startswith("Error code:") or "BadRequestError" in resp_str:
                    consecutive_api_errors += 1
                    if consecutive_api_errors >= 3:
                        print(f"[run_cua_mypcbench] {task_id}: 3 consecutive API "
                              f"errors, aborting. Last: {resp_str[:160]}", file=sys.stderr)
                        break
                else:
                    consecutive_api_errors = 0
                consecutive_empty += 1
                has_pending = (
                    bool(getattr(agent, "_pending_bash_result", "")) or any(
                        len(getattr(agent, attr, []) or []) > 0
                        for attr in ("messages", "pending_items", "pending_tool_responses")
                    )
                )
                if has_pending and consecutive_empty < args.max_steps:
                    obs = env._get_obs()
                    step_num += 1
                    continue
                # Genuinely nothing to do — stop.
                break
            consecutive_empty = 0
            consecutive_api_errors = 0
            usage = _extract_usage(agent)
            for action in actions:
                obs, reward, done, info = env.step(action, args.sleep_after_execution)
                step_num += 1
                ts = _timestamp()
                screenshot_file = ""
                shot = obs.get("screenshot") if isinstance(obs, dict) else None
                if shot:
                    screenshot_file = f"step_{step_num}_{ts}.png"
                    (result_dir / screenshot_file).write_bytes(shot)
                row = {
                    "step_num": step_num,
                    "action_timestamp": ts,
                    "action": action if isinstance(action, str) else str(action),
                    "response": response if isinstance(response, str) else str(response),
                    "model_usage": usage,
                    "reward": reward,
                    "done": bool(done),
                    "info": info if isinstance(info, dict) else {},
                    "screenshot_file": screenshot_file,
                }
                with open(traj_path, "a", encoding="utf-8") as tf:
                    tf.write(json.dumps(row, ensure_ascii=False) + "\n")
                if done or step_num >= args.max_steps:
                    done = True
                    break
        print(f"[run_cua_mypcbench] {task_id}: {step_num} steps, done={done}")
    except Exception as exc:  # noqa: BLE001
        exit_code = 1
        print(f"[run_cua_mypcbench] ERROR for {task_id}: {exc}", file=sys.stderr)
        traceback.print_exc()
        # Always leave at least one trajectory row so the orchestrator can read
        # a response instead of hanging on an empty dir.
        if step_num == 0:
            with open(traj_path, "a", encoding="utf-8") as tf:
                tf.write(json.dumps({
                    "step_num": 1,
                    "action_timestamp": _timestamp(),
                    "action": "FAIL",
                    "response": f"[ERROR] runner crashed: {exc}",
                    "model_usage": {},
                    "reward": 0,
                    "done": True,
                    "info": {"fail": True},
                    "screenshot_file": "",
                }, ensure_ascii=False) + "\n")
        if env is not None:
            _write_vm_info()
    finally:
        if env is not None:
            try:
                env.close()
            except Exception as exc:  # noqa: BLE001
                print(f"[run_cua_mypcbench] env.close error: {exc}", file=sys.stderr)

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
