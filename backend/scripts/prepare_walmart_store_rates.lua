-- Owner-only provisioning via redis-cli --eval. KEYS are control, then one
-- rates hash per approved store. No mode means preview. Never reset counters.
local prefix = '{walmart-cloud-safety}:rates:v1:'
local mode = ARGV[1] or 'preview'
if #ARGV > 1 or (mode ~= 'preview' and mode ~= 'apply') or #KEYS < 2
    or KEYS[1] ~= '{walmart-cloud-safety}:control'
    or redis.call('PTTL', KEYS[1]) ~= -1 then
    return redis.error_reply('STOP invalid arguments or control')
end
local stores, missing = {}, {}
for i = 2, #KEYS do
    local key = KEYS[i]
    local store = string.sub(key, #prefix + 1)
    if key ~= prefix .. store or stores[store] or
       not (store:match('^CN%d%d%d%d$') or store:match('^HK%d%d%d%d$')) then
        return redis.error_reply('STOP invalid or duplicate store')
    end
    stores[store] = true
    local ok, policy = pcall(cjson.decode, redis.call('HGET', KEYS[1], 'policy:' .. store) or '')
    if not ok or type(policy) ~= 'table' or policy.schema ~= 1 or policy.store ~= store
        or type(policy.revision) ~= 'number' or policy.revision < 1
        or type(policy.scopes) ~= 'table' or not next(policy.scopes) then
        return redis.error_reply('STOP missing or invalid policy for ' .. store)
    end
    local ttl = redis.call('PTTL', key)
    if ttl == -2 then
        missing[#missing+1] = store
    elseif ttl ~= -1 or redis.call('HGET', key, 'store') ~= store then
        return redis.error_reply('STOP inconsistent rate state for ' .. store)
    end
end
if mode == 'apply' then
    for _, store in ipairs(missing) do
        redis.call('HSETNX', prefix .. store, 'store', store)
    end
end
return {'mode=' .. mode, 'stores=' .. (#KEYS-1), 'existing=' .. (#KEYS-1-#missing),
        (mode == 'apply' and 'created=' or 'would_create=') .. #missing, unpack(missing)}
