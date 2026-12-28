"""Safe, append-only tracing. Never log adapter text, payloads or exception messages."""

import json
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

_run = os.environ.setdefault("ADS_TRACE_RUN", uuid4().hex[:12])
_started = time.monotonic()
_store = "batch"
_stage = "启动"
_file = (
    Path(__file__).resolve().parent.parent
    / "logs"
    / (str(datetime.now(UTC).astimezone().date()) + ".jsonl")
)
if os.environ.get("ADS_TRACE_DIR"):
    _file = Path(os.environ["ADS_TRACE_DIR"]) / (
        str(datetime.now(UTC).astimezone().date()) + ".jsonl"
    )


def bind(code):
    global _store
    _store = code if re.fullmatch(r"(CN|HK)[0-9]{4}", code) else "unknown"


def event(action, **fields):
    try:
        row = dict(
            time=datetime.now().astimezone().isoformat(timespec="milliseconds"),
            run=_run,
            store=_store,
            pid=os.getpid(),
            stage=_stage,
            action=action,
            elapsed_s=round(time.monotonic() - _started, 3),
            **fields,
        )
        _file.parent.mkdir(exist_ok=True)
        with _file.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    except (OSError, TypeError, ValueError):
        if sys.stderr:
            print("ADS_TRACE_WRITE_FAILED", file=sys.stderr, flush=True)


def step(name, **fields):
    global _stage
    _stage = name
    event("开始", **fields)


def failure(exc):
    frames = []
    tb = exc.__traceback__
    while tb:
        frame = tb.tb_frame.f_code
        if Path(frame.co_filename).name in {
            "observe.py",
            "import_files.py",
            "batch_download_all_stores.py",
            "ziniao.py",
            "store_import.py",
        }:
            frames.append(
                f"{Path(frame.co_filename).name}:{frame.co_name}:{tb.tb_lineno}"
            )
        tb = tb.tb_next
    reasons = (
        "登录表单提交 3 次仍未跳转",
        "等待进入 Seller Center 登录超时",
        "紫鸟起始页未点到",
        "未点到「沃尔玛广告管理中心」",
        "未能进入 Billing Manager",
        "紫鸟 WebDriver 客户端启动超时",
        "遇到沃尔玛 /blocked 拦截",
        "ChromeDriver 连接失败",
        "startBrowser 失败",
        "接口凭据或权限错误",
        "cache account",
        "local only",
        "reconciliation",
        "stale",
        "unbound account",
        "store mapping",
    )
    msg = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ""
    reason = next((s for s in reasons if s in msg), None)
    event("失败", error=type(exc).__name__, reason=reason, frames=frames)


def adapter_event(message, *_):
    # Translate known, static markers only. The original may contain URLs and secrets.
    for marker in (
        "紫鸟 WebDriver 端口 16851 已就绪",
        "紫鸟 WebDriver 端口未监听",
        "startBrowser 返回临时错误",
        "startBrowser 成功",
        "ChromeDriver 初次连接失败",
        "打开紫鸟店铺起始页",
        "原生点击「打开账号」",
        "登录表单补点登录按钮",
        "第 2 次尝试",
        "已进入 Seller Center",
        "切换至目标标签页",
        "窗口信息不完整，兼容检查未识别标签页",
        "原生点击左侧「广告」",
        "未点到左侧广告菜单",
        "当前广告页未出现",
        "广告主页就绪",
        "点击沃尔玛广告管理中心",
        "未等到 Ad Center",
        "进入 Ad Center 页面",
        "已原生点击 Go to Billing Manager",
        "未渲染出 Go to Billing Manager",
        "Billing Manager 就绪",
        "stopBrowser 调用异常",
        "stopBrowser statusCode",
    ):
        if marker in message:
            event(marker)
            return
