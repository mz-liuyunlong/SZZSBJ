"""Single-store pilot. Run with Python 3.13, calling the existing Windows browser adapter."""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def api(path, lease="", body=None):
    headers = {
        "Authorization": "Bearer " + os.environ["ADS_PILOT_DEVICE_TOKEN"],
        "Content-Type": "application/json",
    }
    if lease:
        headers["X-ADS-Lease"] = lease
    req = Request(
        "http://127.0.0.1:58123/api/ads/billing/device/" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
    )
    with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=25) as res:
        return json.load(res)["data"]


def protect(data: bytes, *, decrypt: bool = False) -> bytes:
    """Keep the short-lived lease and payment data out of plaintext on disk."""
    operation = "Unprotect" if decrypt else "Protect"
    script = """
    $ErrorActionPreference='Stop'
    Add-Type -AssemblyName System.Security
    $buffer=New-Object System.IO.MemoryStream
    [Console]::OpenStandardInput().CopyTo($buffer)
    $result=[Security.Cryptography.ProtectedData]::OPERATION(
        $buffer.ToArray(), $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
    [Console]::OpenStandardOutput().Write($result, 0, $result.Length)
    """.replace("OPERATION", operation)
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        input=data,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdout=subprocess.PIPE,
        check=True,
        timeout=15,
        env={k: v for k, v in os.environ.items() if k != "ADS_PILOT_DEVICE_TOKEN"},
    ).stdout


def capture(folder, job, export):
    if export:
        from ziniao import read_export

        return read_export(
            export, date.fromisoformat(job["start"]), date.fromisoformat(job["end"])
        )
    env = os.environ.copy()
    env.pop("ADS_PILOT_DEVICE_TOKEN", None)
    env["PYTHONUTF8"] = "1"
    output = subprocess.run(
        [
            folder / ".venv/Scripts/python.exe",
            Path(__file__).with_name("ziniao.py"),
            folder,
            job["start"],
            job["end"],
        ],
        stdout=subprocess.PIPE,
        env=env,
        check=True,
        timeout=1500,
    )
    data = json.loads(output.stdout.decode("utf-8"))
    data["captured_at"] = datetime.now(UTC).isoformat()
    return data


def run(folder: Path, pending: Path, export=None):
    from pilot_config import ADV, STORE

    if pending.exists():
        job, data = json.loads(protect(pending.read_bytes(), decrypt=True))
        if (job["store_code"], job["advertiser_id"]) != (STORE, ADV):
            raise ValueError("Unexpected pending task")
    else:
        job = api("claim", body={})
        if not job:
            print("No assignment")
            return
        if (job["store_code"], job["advertiser_id"]) != (STORE, ADV):
            raise ValueError("Unexpected task")
        print("Claimed", job["run_id"], flush=True)
        stop = threading.Event()

        def heartbeat():
            while not stop.wait(30):
                try:
                    api(job["run_id"] + "/heartbeat", job["lease"], {})
                except OSError:
                    print("Heartbeat interrupted", flush=True)

        t = threading.Thread(target=heartbeat, daemon=True)
        t.start()
        try:
            data = capture(folder, job, export)
            temp = pending.with_suffix(".part")
            temp.write_bytes(protect(json.dumps([job, data]).encode()))
            temp.replace(pending)
        except Exception as exc:
            api(job["run_id"] + "/result", job["lease"], "ADS_CAPTURE_FAILED")
            raise ValueError("Capture or export validation failed") from exc
        finally:
            stop.set()
            t.join(timeout=26)
    for attempt in range(6):
        try:
            receipt = api(job["run_id"] + "/result", job["lease"], data)
            for _ in range(15):
                if receipt["stage"] in ("published", "failed"):
                    print(receipt, flush=True)
                    pending.unlink()
                    return receipt["stage"]
                time.sleep(2)
                receipt = api(job["run_id"] + "/receipt", job["lease"])
        except HTTPError as e:
            print("Server status", e.code, flush=True)
            if e.code < 500:
                raise
        except OSError:
            print("Transmission interrupted", flush=True)
        time.sleep(2**attempt)
    raise TimeoutError("No final receipt. Keep pending batch for recovery.")


def listen(folder, pending, export, continuous):
    while True:
        try:
            status = run(folder, pending, export)
            if not continuous:
                return int(status == "failed")
        except HTTPError as exc:
            # A rejected lease or credential requires intervention. Preserve the batch.
            print("Server status", exc.code, flush=True)
            if not continuous or exc.code < 500:
                return 1
        except OSError:
            print("Connection or local storage unavailable", flush=True)
            if not continuous:
                return 1
        except ValueError:
            print("Check the assigned store and completed export", flush=True)
            if not continuous or pending.exists():
                return 1
        time.sleep(15)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("workspace", type=Path)
    p.add_argument("pending", type=Path)
    p.add_argument(
        "--from-files",
        type=Path,
        help="Read completed export only. Never start a browser.",
    )
    p.add_argument(
        "--listen", action="store_true", help="Poll only after explicit operator start"
    )
    args = p.parse_args()
    import msvcrt

    # A second launcher must not race a pending upload or start another session.
    from pilot_config import STORE

    pending = args.pending.with_name(args.pending.name.replace("{store}", STORE)).resolve()
    with pending.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        sys.exit(
            listen(args.workspace.resolve(), pending, args.from_files, args.listen)
        )
