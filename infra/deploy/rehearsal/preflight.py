"""Exercise real Host.flags against the disposable lab, including broken candidates."""

import json

from exercise import dc, dc_args, root, sr, tag
from release_host import Host


class LabHost(Host):
    def __init__(self):
        self.target = tag
        self.override = {}

    def compose(self, *args, tag=None, **options):
        if tag is None:
            return sr.command(*dc_args, *args, **options)
        assert tag == self.target
        file = root / "candidate.json"
        file.write_text(json.dumps({"services": self.override}))
        return sr.command(*dc_args, "-f", file, *args, **options)


def check_candidate(host, service, settings, error):
    host.override = {service: {"environment": settings}}
    try:
        host.flags(service, True, split=True)
    except ValueError as exc:
        assert error in str(exc), str(exc)
        print("blocked", service, next(iter(settings)), flush=True)
    else:
        raise AssertionError("invalid candidate accepted")


if __name__ == "__main__":
    host = LabHost()
    before = sr.snapshot(dc)
    for service in sr.SPLIT:
        live = host.flags(service, split=True)
        assert host.flags(service, True, split=True) == live
        print("verified", service, flush=True)
    for service in ("sync-lingxing", "celery-beat", "sync-walmart"):
        check_candidate(
            host,
            service,
            {
                "SZZSBJ_WALMART_FILE_STAGE_APPROVED": "0"
                if service == "sync-walmart"
                else "1"
            },
            "file staging permission",
        )
    for key, value in [
        ("PRODUCTLIST_REAL_SYNC_AUTHORIZED", "1"),
        ("INTEGRATION_SYNC_SPLIT_ENABLED", "0"),
        ("TEST_DATABASE_URL", "postgresql+psycopg://probe@db/absent"),
    ]:
        check_candidate(host, "sync-walmart", {key: value}, "application probe failed")
    assert sr.snapshot(dc) == before
    print(
        "PASS: all seven roles, invalid candidates blocked without restarts", flush=True
    )
