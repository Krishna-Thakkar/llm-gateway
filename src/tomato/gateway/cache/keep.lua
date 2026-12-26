-- Keeps an answer, and removes the answers whose time is over.
-- KEYS: 1 vector set with the answers of a scope, 2 sorted set with the time until each may be used
-- ARGV: 1 name of the entry, 2 vector, 3 the entry as JSON, 4 now, 5 until, 6 most entries
local answers, times = KEYS[1], KEYS[2]

-- When Redis runs out of memory it can evict one of the two. Then the scope starts again.
if redis.call('VCARD', answers) ~= redis.call('ZCARD', times) then
  redis.call('DEL', answers, times)
end

redis.call('VADD', answers, 'FP32', ARGV[2], ARGV[1], 'SETATTR', ARGV[3])
redis.call('ZADD', times, ARGV[5], ARGV[1])

-- Members of a vector set have no expiry of their own. A few at a time keeps this short.
local old = redis.call('ZRANGE', times, '-inf', ARGV[4], 'BYSCORE', 'LIMIT', 0, 100)
if #old == 0 and redis.call('ZCARD', times) > tonumber(ARGV[6]) then
  old = redis.call('ZRANGE', times, 0, 0)
end
for _, name in ipairs(old) do
  redis.call('VREM', answers, name)
  redis.call('ZREM', times, name)
end

local last = redis.call('ZRANGE', times, -1, -1, 'WITHSCORES')[2]
redis.call('EXPIREAT', answers, math.ceil(last))
redis.call('EXPIREAT', times, math.ceil(last))
