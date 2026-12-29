"""Main-side seller/group quota. No business rates or schedules in SCF."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Mapping
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

from app.integrations.walmart.provider_rate_catalog import selected_rules_for_request

# Claim every matching group atomically. Changing quotas does not refill a bucket.
_CLAIM = """
local t=redis.call('TIME')
local now=tonumber(t[1])*1000+math.floor(tonumber(t[2])/1000)
local states={}
for i,key in ipairs(KEYS) do
    local cap=tonumber(ARGV[2*i-1])
    local window=tonumber(ARGV[2*i])
    local old=redis.call('HMGET',key,'tokens','last','cap','window','blocked')
    local tokens=cap
    local blocked=0
    if old[1] then
        local previous=tonumber(old[1])
        local last=tonumber(old[2])
        local oldcap=tonumber(old[3])
        local oldwindow=tonumber(old[4])
        blocked=tonumber(old[5])
        if not previous or not last or not oldcap or not oldwindow or not blocked
           or last>now or last<0 or blocked<0 or previous<0 or previous>oldcap
           or oldcap<1 or oldcap>1000000 or oldwindow<1000 or oldwindow>86400000
           or redis.call('PTTL',key)<0 then return -1 end
        -- Conflicting/stale quota definitions must not loosen a live bucket.
        -- A higher approved rate takes effect after the old bucket is idle.
        cap=math.min(cap,oldcap)
        window=math.max(window,oldwindow)
        tokens=math.min(cap, previous + (now-last)*cap/window)
    elseif redis.call('EXISTS',key)==1 then return -1 end
    if blocked>now or tokens<1 then return 0 end
    states[i]={tokens-1,now,cap,window,blocked}
end
for i,key in ipairs(KEYS) do
    local s=states[i]
    redis.call('HSET',key,'tokens',s[1],'last',s[2],'cap',s[3],'window',s[4],'blocked',s[5])
    redis.call('PEXPIRE',key,math.max(s[4]*2,s[5]-now+1000))
end
return 1
"""
_OBSERVE = """
local t=redis.call('TIME')
local now=tonumber(t[1])*1000+math.floor(tonumber(t[2])/1000)
for i,key in ipairs(KEYS) do
    local old=redis.call('HMGET',key,'tokens','last','window','blocked')
    if not old[1] or not tonumber(old[1]) or not tonumber(old[2])
       or not tonumber(old[3]) or not tonumber(old[4])
       or tonumber(old[1])<0 or tonumber(old[2])>now or tonumber(old[3])<1000
       or tonumber(old[3])>86400000 or tonumber(old[4])<0
       or redis.call('PTTL',key)<0 then return -1 end
end
for i,key in ipairs(KEYS) do
    local tokens=tonumber(redis.call('HGET',key,'tokens'))
    local window=tonumber(redis.call('HGET',key,'window'))
    local blocked=tonumber(redis.call('HGET',key,'blocked'))
    local remaining=tonumber(ARGV[1])
    local delay=tonumber(ARGV[2])
    if remaining>=0 then tokens=math.min(tokens,remaining) end
    if ARGV[3]=='1' or remaining==0 then
        tokens=0
        if delay<=0 then delay=window end
        blocked=math.max(blocked,now+math.max(delay,1000))
    end
    redis.call('HSET',key,'tokens',tokens,'last',now,'blocked',blocked)
    redis.call('PEXPIRE',key,math.max(window*2,blocked-now+1000))
end
return 1
"""


# A SPEC search consumes both the ordinary minute bucket and the SPEC day
# bucket. A single provider header cannot identify which one it describes.
# Pause only SPEC, without destroying either bucket's balance or refill clock.
_SPEC_COOLDOWN = """
local t=redis.call('TIME')
local now=tonumber(t[1])*1000+math.floor(tonumber(t[2])/1000)
local key=KEYS[1]
local previous=tonumber(redis.call('HGET',key,'blocked'))
local ttl=redis.call('PTTL',key)
if not previous or previous<0 or ttl<0 then return -1 end
local blocked=math.max(previous, now+tonumber(ARGV[1]))
redis.call('HSET',key,'blocked',blocked)
redis.call('PEXPIRE',key,math.max(ttl,blocked-now+1000))
return 1
"""


def _keys(store: str, rules: list[dict[str, Any]]) -> list[str]:
    return [
        "{walmart-provider-rate}:"
        + hashlib.sha256((store + ":" + rule["group"]).encode()).hexdigest()
        for rule in rules
    ]


def _cooldown(headers: Mapping[str, str]) -> int:
    retry = headers.get("retry-after", "")
    if retry.isascii() and retry.isdecimal() and len(retry) <= 6:
        return min(int(retry) * 1000, 86_400_000)
    value = retry or headers.get(
        "x-next-replenishment-time", headers.get("x-next-replenish-time", "")
    )
    try:
        if value.isascii() and value.isdecimal() and len(value) in (10, 13):
            stamp = int(value) / (1000 if len(value) == 13 else 1)
            seconds = stamp - time.time()
        else:
            try:
                stamp_dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                stamp_dt = parsedate_to_datetime(value)
            if stamp_dt.tzinfo is None:
                return 0
            seconds = stamp_dt.timestamp() - time.time()
        return min(max(int(seconds * 1000), 0), 86_400_000)
    except (ValueError, TypeError, OverflowError):
        return 0


def claim(client: Any, store: str, request: Any) -> int:
    rules = selected_rules_for_request(request)
    if not rules:
        raise ValueError("WALMART_RATE_RULE_REQUIRED")
    keys = _keys(store, rules)
    args = [value for rule in rules for value in (rule["limit"], rule["window_ms"])]
    return client.eval(_CLAIM, len(keys), *keys, *args)


def observe(client: Any, store: str, request: Any, result: Any) -> int:
    headers = result.headers
    count = headers.get("x-current-token-count", "")
    remaining = int(count) if count.isascii() and count.isdecimal() and len(count) <= 7 else -1
    if remaining < 0 and result.status_code != 429:
        return 1
    rules = selected_rules_for_request(request)
    if rules is None:
        return 1
    if (
        request.wire is None
        and request.key == "items_search"
        and request.query.get("responseFormat") == "SPEC"
    ):
        minute, daily = rules
        if (
            daily["group"] != "provider_items_search_spec"
            or minute["group"] != "provider_items_search"
        ):
            raise ValueError("WALMART_RATE_RULE_INVALID")
        if remaining != 0 and result.status_code != 429:
            return 1
        delay = _cooldown(headers) or minute["window_ms"]
        return client.eval(_SPEC_COOLDOWN, 1, *_keys(store, [daily]), max(delay, 1000))
    keys = _keys(store, rules)
    return client.eval(
        _OBSERVE,
        len(keys),
        *keys,
        remaining,
        _cooldown(headers),
        "1" if result.status_code == 429 else "0",
    )
