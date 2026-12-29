from __future__ import annotations

import os
import shlex
import shutil
import socket
import stat
import subprocess
import time
from pathlib import Path
from typing import Callable
from uuid import UUID


SSH_HOST = "127.0.0.1"
SSH_PORT = 2222
SSH_USER = "student"
SSH_READY_TIMEOUT = 240
SHUTDOWN_TIMEOUT = 120


def need_cmd(name: str) -> None:
    if shutil.which(name) is None:
        raise FileNotFoundError(f"Missing required command in PATH: {name}")


def copy_qcow2(src: Path, dst: Path) -> None:
    subprocess.run(
        ["cp", "--reflink=auto", "--sparse=always", str(src), str(dst)],
        check=True,
    )
    # Nix store paths are read-only. GNU cp preserves those mode bits when
    # creating the destination, but QEMU needs to open the working QCOW2
    # read/write. Keep the copied image private while restoring owner write.
    dst.chmod(dst.stat().st_mode | stat.S_IWUSR)


def copy_plain(src: Path, dst: Path) -> None:
    subprocess.run(["cp", "--reflink=auto", str(src), str(dst)], check=True)
    # UEFI VARS files are mutable VM state and must always be writable.
    dst.chmod(dst.stat().st_mode | stat.S_IWUSR)


def qemu_script_path() -> Path:
    path = Path(__file__).resolve().parents[1] / "run-qemu.sh"
    if not path.is_file():
        raise FileNotFoundError(f"QEMU helper not found: {path}")
    if not (path.stat().st_mode & 0o111):
        raise PermissionError(f"QEMU helper is not executable: {path}")
    return path


def ensure_provisioning_key(key: Path) -> Path:
    if not key.is_file():
        raise FileNotFoundError(
            f"Preparation-host private key not found: {key}. "
            "mct-vm never creates or rotates setup keys automatically."
        )
    return key


def _public_key_identity(text: str) -> tuple[str, str]:
    parts = text.strip().split()
    if len(parts) < 2:
        raise ValueError("Invalid OpenSSH public key; expected '<type> <base64> [comment]'")
    return parts[0], parts[1]


def verify_provisioning_key_pair(*, private_key: Path, public_key: Path) -> None:
    """Verify that the preparation-host private key matches Bunny's versioned public key.

    Comments are deliberately ignored; existing golden images may still carry the
    old ``bernd@tracy`` comment while using exactly the same cryptographic key.
    """
    ensure_provisioning_key(private_key)
    if not public_key.is_file():
        raise FileNotFoundError(f"Versioned Bunny setup public key not found: {public_key}")
    need_cmd("ssh-keygen")

    proc = subprocess.run(
        ["ssh-keygen", "-y", "-f", str(private_key)],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Could not derive a public key from preparation_host_key {private_key}. "
            "Check the key and its passphrase."
        )

    actual = _public_key_identity(proc.stdout or "")
    expected = _public_key_identity(public_key.read_text(encoding="utf-8"))
    if actual != expected:
        raise RuntimeError(
            "preparation_host_key does not match the public setup key built into Bunny: "
            f"{public_key}"
        )


def ssh_base(key: Path) -> list[str]:
    key = ensure_provisioning_key(key)
    return [
        "ssh",
        "-p",
        str(SSH_PORT),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "PasswordAuthentication=no",
        "-o",
        "KbdInteractiveAuthentication=no",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ConnectionAttempts=1",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "LogLevel=ERROR",
        "-i",
        str(key),
        f"{SSH_USER}@{SSH_HOST}",
    ]


def check_ssh_port_free() -> None:
    """Fail only if something is actually listening on the provisioning port.

    Do not probe availability with ``bind()`` here.  After one provisioning VM
    shuts down, TCP connections to its forwarded SSH port may remain in
    ``TIME_WAIT`` briefly.  A plain bind probe can then fail with EADDRINUSE
    even though QEMU itself has already exited and no listener remains.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        if sock.connect_ex((SSH_HOST, SSH_PORT)) == 0:
            raise RuntimeError(
                f"TCP port {SSH_HOST}:{SSH_PORT} already has a listener. "
                "A QEMU provisioning VM may already be running."
            )


def _read_ssh_banner_once(timeout: float = 2.0) -> str:
    try:
        with socket.create_connection((SSH_HOST, SSH_PORT), timeout=timeout) as sock:
            sock.settimeout(timeout)
            data = b""
            while len(data) < 512 and b"\n" not in data:
                chunk = sock.recv(512 - len(data))
                if not chunk:
                    break
                data += chunk
            return data.decode("ascii", errors="replace").strip()
    except (OSError, TimeoutError):
        return ""


def wait_for_ssh_service(*, qemu: subprocess.Popen[bytes] | None, timeout: int = SSH_READY_TIMEOUT) -> None:
    deadline = time.monotonic() + timeout
    last_banner = ""
    while time.monotonic() < deadline:
        if qemu is not None:
            rc = qemu.poll()
            if rc is not None:
                raise RuntimeError(f"QEMU exited before SSH became available (exit {rc})")
        last_banner = _read_ssh_banner_once()
        if last_banner.startswith("SSH-"):
            return
        time.sleep(2)
    detail = f" Last banner data: {last_banner!r}" if last_banner else ""
    raise TimeoutError(f"Guest SSH did not become available within {timeout}s.{detail}")


def verify_ssh_login(key: Path) -> None:
    need_cmd("ssh")
    proc = subprocess.run([*ssh_base(key), "true"], check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Provisioning SSH login failed with {key}. "
            "The key may be wrong, encrypted without an available passphrase, or not authorized in Bunny."
        )


def _guest_boot_id(ssh: list[str], *, timeout: float) -> str:
    proc = subprocess.run(
        [*ssh, "cat /proc/sys/kernel/random/boot_id"],
        capture_output=True, text=True, check=False, timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"SSH boot-ID probe exited {proc.returncode}: {proc.stderr.strip()}")
    try:
        return str(UUID(proc.stdout.strip()))
    except ValueError as exc:
        raise RuntimeError("Guest returned an invalid boot ID") from exc


def reboot_guest(
    *,
    key: Path,
    qemu: subprocess.Popen[bytes],
    timeout: int = SSH_READY_TIMEOUT,
    log: Callable[[str], None] = print,
) -> None:
    """Reboot the guest and prove a new boot over authenticated SSH.

    SSH may already be available again when the reboot request returns. A down/up
    observation is therefore neither necessary nor sufficient to prove a reboot.
    Compare Linux boot IDs instead; the caller still checks hostname and system.
    """
    if timeout <= 0:
        raise ValueError("Reboot timeout must be positive")
    ssh = ssh_base(key)

    def require_running() -> None:
        rc = qemu.poll()
        if rc is not None:
            raise RuntimeError(f"QEMU exited while waiting for guest reboot (exit {rc})")

    require_running()
    previous = _guest_boot_id(ssh, timeout=10)
    log(f"Guest reboot: previous boot ID {previous}; requesting sudo -n systemctl reboot")
    started = time.monotonic()
    deadline = started + timeout
    try:
        proc = subprocess.run(
            [*ssh, "sudo -n systemctl reboot"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            check=False, timeout=min(30, timeout),
        )
    except subprocess.TimeoutExpired as exc:
        output = exc.output or ""
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        log(f"Reboot request SSH timed out after {time.monotonic() - started:.1f}s; checking boot ID"
            + (f": {output.strip()}" if output.strip() else ""))
    else:
        output = (proc.stdout or "").strip()
        log(f"Reboot request SSH exit {proc.returncode} after {time.monotonic() - started:.1f}s"
            + (f": {output}" if output else ""))
        # 255 can mean the connection was interrupted by a successful reboot.
        # Neither that status nor a timed-out SSH request proves failure/success.
        if proc.returncode not in (0, 255):
            raise RuntimeError(f"Guest reboot request failed (exit {proc.returncode}): {output}")

    last_observation = "no authenticated boot ID received after the request"
    while (remaining := deadline - time.monotonic()) > 0:
        require_running()
        try:
            current = _guest_boot_id(ssh, timeout=min(10, remaining))
        except subprocess.TimeoutExpired:
            last_observation = "Authenticated boot-ID probe timed out"
        except RuntimeError as exc:
            last_observation = str(exc)
        else:
            if current != previous:
                require_running()
                log(f"Guest reboot verified after {time.monotonic() - started:.1f}s: {previous} -> {current}")
                return
            last_observation = f"boot ID still {previous}"
        if (remaining := deadline - time.monotonic()) > 0:
            time.sleep(min(2, remaining))
    message = f"Guest reboot not verified within {timeout}s; last observation: {last_observation}"
    log(message)
    raise TimeoutError(message)


def remote_script_command(key: Path, args: list[str]) -> list[str]:
    quoted = " ".join(shlex.quote(arg) for arg in args)
    return [*ssh_base(key), f"bash -s -- {quoted}"]


def start_qemu(
    *,
    arch: str,
    disk: Path,
    vars_file: Path,
    headless: bool,
    discard: bool,
    arduino: bool = False,
    stdout=None,
) -> subprocess.Popen[bytes]:
    if arch not in {"amd64", "arm64"}:
        raise ValueError(f"Unsupported guest architecture: {arch}")
    check_ssh_port_free()
    cmd = [str(qemu_script_path()), "--arch", arch]
    if headless:
        cmd.append("--headless")
    if discard:
        cmd.append("--discard")
    if arduino:
        cmd.append("--arduino")
    cmd.extend(["--ssh", "--port", str(SSH_PORT), "--vars", str(vars_file), str(disk)])
    return subprocess.Popen(cmd, stdout=stdout, stderr=subprocess.STDOUT if stdout is not None else None)


def stop_qemu(qemu: subprocess.Popen[bytes]) -> None:
    if qemu.poll() is not None:
        return
    qemu.terminate()
    try:
        qemu.wait(timeout=10)
    except subprocess.TimeoutExpired:
        qemu.kill()
        qemu.wait(timeout=10)


def poweroff_guest(
    *, key: Path, qemu: subprocess.Popen[bytes], timeout: int = SHUTDOWN_TIMEOUT
) -> None:
    if qemu.poll() is not None:
        raise RuntimeError("QEMU exited before guest poweroff")
    subprocess.run([*ssh_base(key), "sudo systemctl poweroff"], check=False)
    try:
        status = qemu.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        stop_qemu(qemu)
        raise TimeoutError(
            f"QEMU did not exit within {timeout}s after guest poweroff; process was terminated"
        )

    if status != 0:
        raise RuntimeError(f"QEMU exited with status {status} during guest poweroff")

def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
