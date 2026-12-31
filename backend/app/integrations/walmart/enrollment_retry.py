"""Independent corrections for never-activated enrollments, under the owner lock."""

import json
import time

from app.integrations.walmart import enrollment as e
from app.integrations.walmart.contracts import canonical_json, sha256_hex
from app.integrations.walmart.enrollment_files import _rules
from app.integrations.walmart.policy_sync import _require

# No credential material in the journal. Only fingerprints of submitted digests.
_FIELDS = ("seller_client_sha256", "gate", "replay", "files")
_CHANGE = """
local field='enrollment:'..ARGV[1]
local seller='seller-client:'..ARGV[1]
if redis.call('HGET',KEYS[1],'enabled')~='1'
    or redis.call('HGET',KEYS[1],'registry-sync:v1')~=ARGV[2]
    or redis.call('HEXISTS',KEYS[1],'policy:'..ARGV[1])~=0
    or (redis.call('HGET',KEYS[1],field) or '')~=ARGV[3]
    or (redis.call('HGET',KEYS[1],seller) or '')~=ARGV[4]
    or tonumber(redis.call('TIME')[1])>=tonumber(ARGV[5]) then return 0 end
if not redis.call('XADD',KEYS[2],'NOMKSTREAM','*','event',ARGV[6],
    'store',ARGV[1],'summary',ARGV[7]) then return 0 end
local changes={field,ARGV[8]}
if ARGV[9]~='' then
    changes[#changes+1]=seller
    changes[#changes+1]=ARGV[9]
end
redis.call('HSET',KEYS[1],unpack(changes))
return 1
"""


def binding(grant):
    return sha256_hex({k: grant[k] for k in _FIELDS})


def register(db, files, state, grant, authorize):
    """Reserve only absent accounts. Never adopt a pre-existing identity for rotation."""
    control, _, audit = e._KEYS
    code = grant["store"]
    _require(code not in state["active"] and e.valid_store(code))
    key = "enrollment:" + code
    raw = db.hget(control, key)
    pin = db.hget(control, "seller-client:" + code) or b""
    marker = db.hget(control, "registry-sync:v1")
    _require(marker and not db.hexists(control, "policy:" + code))
    identity = {k: grant[k] for k in ("source_account_ref", "store_id", "store")}
    revision = grant.get("generation", 1)
    _require(type(revision) is int and 1 <= revision <= 2147483647)
    target = {
        "identity": identity,
        "generation": revision,
        "binding": binding(grant),
        "proof": {k: sha256_hex(grant[k]) for k in _FIELDS},
    }
    expected = e.acl_rules(code, grant)
    expected["wmt-" + code.lower() + "-files"] = _rules(code)["executor"]
    clients = {"gate": db, "replay": db, "files": files.client}

    def change(previous, updated, event, expires, new_pin=""):
        summary = canonical_json(
            {
                "identity": identity,
                "generation": revision,
                "binding": target["binding"],
                "grant": sha256_hex(grant),
            }
        )
        _require(
            db.eval(
                _CHANGE,
                2,
                control,
                audit,
                code,
                marker,
                previous,
                pin,
                expires,
                event,
                summary,
                updated,
                new_pin,
            )
            == 1
        )

    if raw is None:
        _require(not pin and not db.exists(e._RATE_PREFIX + code))
        _require(
            all(clients[name.rsplit("-", 1)[1]].acl_getuser(name) is None for name in expected)
        )
        change(b"", canonical_json(target), "enrollment_reserved", grant["expires"])
        return
    _require(raw != b"active")
    current = json.loads(raw)
    if current == target:
        return
    previous = current.get("previous", current)
    _require(previous["identity"] == identity and revision == previous["generation"] + 1)
    pending = canonical_json({"previous": previous, "next": target})
    _require(raw in (canonical_json(previous), pending) and authorize is not None)
    ticket = authorize()
    expires = ticket["expires"]
    _require(type(expires) is int and time.time() < expires <= time.time() + 3600)
    _require(
        ticket
        == {
            **identity,
            "previous": previous["binding"],
            "generation": revision,
            "target": sha256_hex(grant),
            "expires": expires,
        }
        and type(ticket["generation"]) is int
    )
    deadline = min(expires, grant["expires"])
    _require(not pin or sha256_hex(pin.decode()) == previous["proof"]["seller_client_sha256"])
    remove = []
    for user, permissions in expected.items():
        role = user.rsplit("-", 1)[1]
        client = clients[role]
        record = client.acl_getuser(user)
        if record is None:
            continue
        _require(
            "on" in record["flags"]
            and "nopass" not in record["flags"]
            and len(record["passwords"]) == 1
            and sha256_hex(record["passwords"][0]) == previous["proof"][role]
            and e.matches_permissions(record, permissions)
        )
        if record["passwords"] != [grant[role]]:
            remove.append((client, user))
    # Reject reused passwords before retiring any identity.
    for client in (db, files.client):
        for name in client.acl_users():
            hashes = set(client.acl_getuser(name)["passwords"])
            for role, instance in clients.items():
                if instance is not client or name != f"wmt-{code.lower()}-{role}":
                    _require(grant[role] not in hashes)
    change(raw, pending, "enrollment_correction_intent", deadline)
    # DELUSER also closes old sessions. Never delete data, selectors of shared
    # accounts, or replay history. A crash resumes with the same approved target.
    for client, user in remove:
        _require(time.time() < deadline and client.acl_deluser(user) == 1)
    _require(db.acl_save() and files.client.acl_save())
    change(
        pending,
        canonical_json(target),
        "enrollment_correction_reserved",
        deadline,
        grant["seller_client_sha256"],
    )
