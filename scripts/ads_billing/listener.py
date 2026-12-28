"""One interactive Windows account, one serial ADS listener. No local scheduler."""

import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from agent import protect
from redis import Redis
from redis.exceptions import RedisError

STAGES = {
    "启动店铺及连接浏览器": "browser",
    "登录 Seller Center": "login",
    "进入广告中心及账单页": "advertising",
    "识别广告主": "identity",
    "查询账单列表": "list",
    "核对全量及分段列表": "compare",
    "核对历史账单覆盖": "history",
    "下载账单明细": "detail",
}
ACTIONS = {
    "已进入 Seller Center": "seller",
    "Billing Manager 就绪": "billing",
    "清理本次店铺窗口": "cleanup",
    "账单采集完成": "captured",
}


def atomic(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def packets(data):
    sha = hashlib.sha256(data).hexdigest()
    parts = (len(data) + 65535) // 65536
    if not 1 <= parts <= 128:
        raise ValueError("size")
    for i in range(parts):
        yield {
            "kind": "chunk",
            "sha": sha,
            "parts": parts,
            "part": i,
            "body": base64.b64encode(data[i * 65536 : (i + 1) * 65536]).decode(),
        }
    yield {"kind": "result", "sha": sha, "parts": parts}


def safe_step(row):
    action = row.get("action")
    stage = row.get("stage")
    label = ACTIONS.get(action) or (
        STAGES.get(stage) if action in ("开始", "接口响应") else None
    )
    if not label:
        return None
    count = row.get("full", row.get("invoices", 0))
    return {
        "label": label,
        "http": max(0, row.get("status") or 0),
        "count": count,
        "elapsed": int(row["elapsed_s"] * 1000),
    }


def reason(row):
    if row.get("error") == "StoreBlockedError" or "/blocked" in (
        row.get("reason") or ""
    ):
        return "blocked"
    if row.get("stage") == "登录 Seller Center":
        return "login_timeout" if "超时" in (row.get("reason") or "") else "login"
    if row.get("stage") == "进入广告中心及账单页":
        return "navigation"
    if STAGES.get(row.get("stage")) in ("list", "history", "compare"):
        return "coverage"
    return "capture"


class Listener:
    def __init__(self, redis, device, state, workspace, root):
        if not re.fullmatch("[a-zA-Z0-9_-]{1,40}", device):
            raise ValueError("device")
        self.redis = redis
        self.prefix = "ads:v1:" + device + ":"
        self.state = state
        self.workspace = workspace
        self.root = root
        self.pending = state / "delivery.dpapi"

    def save(self, job):
        atomic(self.pending, protect(json.dumps(job).encode()))

    def send(self, job, kind, **fields):
        envelope = {k: job[k] for k in ("run", "code", "lease")}
        self.redis.xadd(
            self.prefix + "events",
            {"data": json.dumps(dict(envelope, v=1, kind=kind, **fields))},
        )

    def answer(self, job):
        key = (
            self.prefix
            + "ack:"
            + job["run"]
            + ":"
            + hashlib.sha256(job["lease"].encode()).hexdigest()
        )
        replies = self.redis.xrevrange(key, count=1)
        if not replies:
            return ""
        ack = replies[0][1]
        status = ack[b"status"].decode()
        if (
            status == "granted"
            and time.time() * 1000 - int(replies[0][0].split(b"-")[0]) > 90000
        ):
            return ""
        if status == "published" and (
            not job.get("batch")
            or ack[b"sha"].decode() != hashlib.sha256(job["batch"].encode()).hexdigest()
        ):
            raise ValueError("receipt mismatch")
        return status

    def capture(self, job):
        code = job["code"]
        cache = self.state / "data" / (code + ".json")
        prior = json.loads(cache.read_bytes())
        if prior["store_code"] != code or prior["advertiser_id"] != job["adv"]:
            raise ValueError("binding")
        (folder,) = [p for p in self.root.glob(code + "-*") if p.is_dir()]
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "PYTHONPATH",
                "DATABASE_URL",
                "ADS_PILOT_DEVICE_TOKEN",
                "CELERY_BROKER_URL",
                "ADS_QUEUE_URL",
            )
        }
        env.update(
            ADS_TRACE_DIR=str(self.state / "logs"),
            ADS_TRACE_RUN=job["run"],
            ADS_DATE_START=job["start"],
            ADS_DATE_END=job["end"],
            PYTHONUTF8="1",
        )
        return subprocess.run(
            [
                self.workspace / ".venv/Scripts/python.exe",
                "-B",
                Path(__file__).with_name("observe.py").resolve(),
                self.workspace,
                folder,
                job["adv"],
                cache,
            ],
            cwd=self.workspace,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            timeout=1800,
            check=False,
        )

    def collect(self, job):
        job["started"] = True
        self.save(job)
        last = {}
        path = (
            self.state
            / "logs"
            / (datetime.now(UTC).astimezone().date().isoformat() + ".jsonl")
        )
        offset = path.stat().st_size if path.exists() else 0
        beat = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(self.capture, job)
            while True:
                done = work.done()
                if path.exists():
                    with path.open("rb") as stream:
                        stream.seek(offset)
                        for raw in stream:
                            if not raw.endswith(b"\n"):
                                break
                            offset += len(raw)
                            try:
                                row = json.loads(raw)
                            except ValueError:
                                continue
                            if (
                                row.get("run") != job["run"]
                                or row.get("store") != job["code"]
                            ):
                                continue
                            if row.get("action") == "失败":
                                last = row
                            item = safe_step(row)
                            if item and len(job["steps"]) < 198:
                                if item["label"] == "detail" and any(
                                    x["label"] == "detail" for x in job["steps"]
                                ):
                                    continue
                                job["steps"].append(item)
                                try:
                                    self.send(
                                        job, "step", seq=len(job["steps"]), **item
                                    )
                                except RedisError:
                                    pass
                if done:
                    break
                if time.monotonic() >= beat:
                    try:
                        self.send(job, "beat")
                        beat = time.monotonic() + 30
                    except RedisError:
                        pass
                time.sleep(2)
            result = work.result()
        if result.returncode:
            job["error"] = "busy" if result.returncode == 20 else reason(last)
        else:
            data = json.loads(result.stdout)
            data.update(
                store_code=job["code"], advertiser_id=job["adv"], currency_code="USD"
            )
            raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            if len(raw.encode()) > 8388608:
                raise ValueError("size")
            job["batch"] = raw
            job["steps"].append({"label": "upload"})
        self.save(job)

    def once(self):
        if self.pending.exists():
            job = json.loads(protect(self.pending.read_bytes(), decrypt=True))
        else:
            rows = self.redis.xrange(self.prefix + "jobs", count=1)
            if not rows:
                return False
            fields = rows[0][1]
            code = fields[b"code"].decode()
            if fields[b"v"] != b"1" or not re.fullmatch("(CN|HK)[0-9]{4}", code):
                raise ValueError("job")
            job = {
                "run": str(UUID(fields[b"run"].decode())),
                "code": code,
                "adv": fields[b"adv"].decode(),
                "start": date.fromisoformat(fields[b"start"].decode()).isoformat(),
                "end": date.fromisoformat(fields[b"end"].decode()).isoformat(),
                "lease": secrets.token_hex(32),
                "steps": [{"label": "start"}],
            }
            self.save(job)
        status = self.answer(job)
        if status in ("published", "failed", "rejected", "canceled"):
            if status == "published":
                atomic(
                    self.state / "data" / (job["code"] + ".json"), job["batch"].encode()
                )
                self.pending.unlink()
            else:
                self.pending.replace(self.state / (job["run"] + ".failed.dpapi"))
            atomic(
                self.state / "last.status",
                f"{job['code']} {job['run']} {status}".encode(),
            )
            return True
        if self.redis.xlen(self.prefix + "events") >= 350:
            return False
        if 0 <= time.time() - job.get("sent", 0) < 60:
            return False
        if not job.get("started"):
            if status != "granted":
                self.send(job, "claim")
                return False
            try:
                self.send(job, "step", seq=1, label="start")
                self.collect(job)
            except subprocess.TimeoutExpired:
                job["error"] = "timeout"
            except (OSError, ValueError, KeyError, TypeError):
                job["error"] = "capture"
        if "batch" not in job:
            job.setdefault("error", "interrupted")
        job["sent"] = time.time()
        self.save(job)
        for i, step in enumerate(job["steps"], 1):
            self.send(job, "step", seq=i, **step)
        if job.get("error"):
            self.send(job, "failed", label=job["error"])
        else:
            for packet in packets(job["batch"].encode()):
                self.send(job, **packet)
        return False


def enroll(state, device):
    from getpass import getpass
    from urllib.parse import urlsplit

    if not re.fullmatch("[a-zA-Z0-9_-]{1,40}", device):
        raise ValueError("device")
    url = getpass("Private ADS Redis URL: ")
    try:
        parsed = urlsplit(url)
        if not (
            parsed.username
            and parsed.password
            and parsed.hostname
            and not parsed.query
            and parsed.path in ("", "/", "/0")
            and not parsed.fragment
            and (
                parsed.scheme == "rediss"
                or (parsed.scheme == "redis" and parsed.hostname == "127.0.0.1")
            )
        ):
            raise ValueError
        client = Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5)
        client.xrange("ads:v1:" + device + ":jobs", count=1)
    except (ValueError, RedisError, OSError):
        raise SystemExit("Check device endpoint or access") from None
    with (state / "redis.dpapi").open("xb") as f:
        f.write(protect(url.encode()))
    with (state / "device.txt").open("x", encoding="ascii") as f:
        f.write(device)


def main():
    import msvcrt

    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--enroll")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.enroll:
        enroll(args.state, args.enroll)
        return
    if not args.workspace or not args.root:
        parser.error("workspace and root required")
    args.state.mkdir(parents=True, exist_ok=True)
    with (args.state / "run.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        url = protect((args.state / "redis.dpapi").read_bytes(), decrypt=True).decode()
        client = Redis.from_url(url, socket_timeout=8, socket_connect_timeout=5)
        worker = Listener(
            client,
            (args.state / "device.txt").read_text().strip(),
            args.state,
            args.workspace,
            args.root,
        )
        while True:
            try:
                finished = worker.once()
                atomic(
                    args.state / "listener.status",
                    f"{int(time.time())} connected".encode(),
                )
                time.sleep(30 if finished else 10)
            except RedisError:
                atomic(
                    args.state / "listener.status",
                    f"{int(time.time())} disconnected".encode(),
                )
                time.sleep(20)


if __name__ == "__main__":
    main()
