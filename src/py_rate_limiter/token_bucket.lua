local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local permits = tonumber(ARGV[3])

local tokens = capacity
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local last = now
local saved = redis.call('GET', key)
if saved then
    local state = cjson.decode(saved)
    if state.capacity ~= ARGV[1] or state.rate ~= ARGV[2] then
        return 2
    end
    tokens = tonumber(state.tokens)
    last = tonumber(state.last)
end

-- Keep a high-water mark so backward wall-clock steps never mint tokens twice.
local effective_now = math.max(last, now)
local elapsed = (effective_now - last) / 1000
tokens = math.min(capacity, tokens + elapsed * rate)
local allowed = 0
if tokens >= permits then
    tokens = tokens - permits
    allowed = 1
end

-- Store numeric state as strings to preserve double precision through cjson.
local state = cjson.encode({
    capacity = ARGV[1],
    rate = ARGV[2],
    tokens = string.format('%.17g', tokens),
    last = string.format('%.0f', effective_now)
})
if rate > 0 then
    local ttl = math.ceil(capacity * 1000 / rate) + 1 + (effective_now - now)
    redis.call('SET', key, state, 'PX', string.format('%.0f', ttl))
else
    redis.call('SET', key, state)
end
return allowed
