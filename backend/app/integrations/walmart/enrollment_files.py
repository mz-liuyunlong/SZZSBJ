"""Owner-only, additive provisioning for the separate file data plane."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from app.integrations.walmart.enrollment import matches_permissions
from app.integrations.walmart.file_stage import _base
from app.integrations.walmart.policy_sync import _require


def _rules(code):
    upload, download = (
        _base(code, direction, "0" * 32).rsplit(":", 2)[0] + ":*"
        for direction in ("upload", "download")
    )
    return {
        "main": [f"(+set ~{upload})", f"(+get ~{download})"],
        "owner": [f"(+get ~{upload})"],
        "executor": ["+ping", f"(+get ~{upload})", f"(+set ~{download})"],
    }


def _active(record):
    return (
        record
        and "on" in record["flags"]
        and "nopass" not in record["flags"]
        and record["passwords"]
    )


def _shared(record, role):
    # Never reset, replace or re-purpose an existing account. Only dedicated
    # file identities with exact directional selectors can be extended.
    _require(
        _active(record)
        and not record["keys"]
        and not record["channels"]
        and record["categories"] == ["-@all"]
        and set(record["commands"]) <= {"+ping"}
    )
    found = set()
    for row in record["selectors"]:
        selector = dict(zip(row[::2], row[1::2], strict=True))
        commands = selector["commands"].split()
        _require(not selector["channels"] and len(commands) == 2 and commands[0] == "-@all")
        for key in selector["keys"].split():
            parts = key.split(":")
            _require(len(parts) == 6)
            item = f"({commands[1]} {key})"
            _require(item in _rules(parts[3])[role])
            found.add(item)
    return found


def _verify(db, user, code, role):
    for direction in ("upload", "download"):
        key = _base(code, direction, "0" * 32) + "0"
        for verb, args in (("GET", []), ("SET", ["check"])):
            expected = (direction, verb) in {
                "main": {("upload", "SET"), ("download", "GET")},
                "owner": {("upload", "GET")},
                "executor": {("upload", "GET"), ("download", "SET")},
            }[role]
            result = db.execute_command("ACL", "DRYRUN", user, verb, key, *args)
            if expected:
                _require(result == b"OK")
            else:
                _require(isinstance(result, bytes) and b"no permissions" in result.lower())


@dataclass(frozen=True)
class FileAccounts:
    client: Any
    main: str
    owner: str

    def check(self, control):
        db = self.client
        _require(
            self.main != self.owner
            and all(
                re.fullmatch("[a-zA-Z0-9_-]{1,64}", name)
                and name != "default"
                and not re.fullmatch("wmt-(cn|hk)[0-9]{4}-files", name)
                for name in (self.main, self.owner)
            )
        )
        first = control.info("server")["run_id"]
        second = db.info("server")["run_id"]
        _require(first and second and first != second)
        for instance in (control, db):
            _require(instance.config_get("aclfile").get("aclfile"))

    def proof(self, code, expected=None):
        """Recheck persisted identity after a crash; never journal the ACL hash itself."""
        _rules(code)
        record = self.client.acl_getuser(f"wmt-{code.lower()}-files")
        _require(_active(record) and len(record["passwords"]) == 1)
        digest = record["passwords"][0]
        _require(expected is None or digest == expected)
        self.provision(code, {"files": digest}, verify_only=True)
        return hashlib.sha256(f"files:{code}:{digest}".encode()).hexdigest()

    def provision(self, code, grant, *, verify_only=False, preflight=False):
        db = self.client
        rules = _rules(code)
        user = f"wmt-{code.lower()}-files"
        digest = grant["files"]
        _require(re.fullmatch("[a-f0-9]{64}", digest))
        members = {"main": self.main, "owner": self.owner}
        additions = {}
        for role, name in members.items():
            existing = _shared(db.acl_getuser(name), role)
            additions[name] = [r for r in rules[role] if r not in existing]
        current = db.acl_getuser(user)
        if not verify_only:
            for name in db.acl_users():
                if name != user:
                    _require(
                        not set(db.acl_getuser(name)["passwords"])
                        & {grant[k] for k in ("gate", "replay", "files")}
                    )
            if current is None and preflight:
                return
            if current is None:
                db.execute_command("ACL", "SETUSER", user, "on", "#" + digest, *rules["executor"])
                current = db.acl_getuser(user)
        _require(
            _active(current)
            and current["passwords"] == [digest]
            and matches_permissions(current, rules["executor"])
        )
        if preflight:
            return
        for role, name in members.items():
            if additions[name]:
                _require(not verify_only)
                db.execute_command("ACL", "SETUSER", name, *additions[name])
            _require(set(rules[role]) <= _shared(db.acl_getuser(name), role))
            _verify(db, name, code, role)
        _verify(db, user, code, "executor")
        if not verify_only:
            _require(db.acl_save())
