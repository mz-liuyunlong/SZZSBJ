"""Read-only signing-key metadata audit; never open or disclose key contents."""

from __future__ import annotations

import argparse
import stat
from pathlib import Path


def audit_key(path: Path, *, owner_uid: int, group_gid: int) -> tuple[str, ...]:
    """Check leaf metadata only; not an effective IAM or filesystem ACL audit."""
    try:
        info = path.lstat()
    except OSError:
        return ("KEY_METADATA_UNAVAILABLE",)
    if not stat.S_ISREG(info.st_mode):
        return ("KEY_NOT_REGULAR_FILE",)
    failures = []
    if info.st_uid != owner_uid or info.st_gid != group_gid:
        failures.append("KEY_OWNERSHIP_INVALID")
    if stat.S_IMODE(info.st_mode) not in (0o400, 0o440, 0o600, 0o640):
        failures.append("KEY_MODE_INVALID")
    if info.st_nlink != 1:
        failures.append("KEY_LINK_COUNT_INVALID")
    if not 1 <= info.st_size <= 16 * 1024:
        failures.append("KEY_SIZE_INVALID")
    return tuple(failures)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", required=True, type=Path)
    parser.add_argument("--owner-uid", required=True, type=int)
    parser.add_argument("--group-gid", required=True, type=int)
    args = parser.parse_args()
    if args.owner_uid < 0 or args.group_gid < 0:
        raise SystemExit("EXPECTED_OWNERSHIP_INVALID")
    failures = audit_key(args.path, owner_uid=args.owner_uid, group_gid=args.group_gid)
    print("KEY_METADATA_AUDIT=" + ("FAIL" if failures else "PASS"))
    for failure in failures:
        print(failure)
    print("KEY_CONTENT_READ=NO")
    print("IAM_AND_ACL_VERIFIED=NO")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
