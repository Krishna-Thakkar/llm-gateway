-- Decides whether a request may run, and holds back its estimated cost.
-- Everything happens in one script, so parallel requests cannot all see the same free place.
local window_key, spent_key, reservations_key = KEYS[1], KEYS[2], KEYS[3]
local call = {
  id = ARGV[1], reservation = ARGV[2], reservation_seconds = tonumber(ARGV[3]),
  rpm = tonumber(ARGV[4]), window = tonumber(ARGV[5]),
  -- Empty means that there is no budget.
  token_budget = tonumber(ARGV[6]), money_budget = tonumber(ARGV[7]),
}

-- The clock of Redis is the same for every worker.
local time = redis.call('TIME')
local now = tonumber(time[1]) + tonumber(time[2]) / 1000000

redis.call('ZREMRANGEBYSCORE', window_key, '-inf', now - call.window)
local used = redis.call('ZCARD', window_key)

-- Milliseconds until the request at this position leaves the window. The oldest one is at 0.
local function leaves_in(position)
  local entry = redis.call('ZRANGE', window_key, position, position, 'WITHSCORES')
  local left = entry[2] and tonumber(entry[2]) + call.window - now or call.window
  return math.floor(left * 1000 + 0.5)
end

if used >= call.rpm then
  return { 'rate', used, leaves_in(used - call.rpm), 0, 0 }
end

local spent = redis.call('HMGET', spent_key, 'prompt_tokens', 'completion_tokens', 'micro_inr')
local tokens = tonumber(spent[1] or 0) + tonumber(spent[2] or 0)
local money = tonumber(spent[3] or 0)

-- Reservations of workers that died run out.
redis.call('ZREMRANGEBYSCORE', reservations_key, '-inf', now)
local held_tokens, held_money = 0, 0
for _, reservation in ipairs(redis.call('ZRANGE', reservations_key, 0, -1)) do
  local more_tokens, more_money = string.match(reservation, ':(%d+):(%d+)$')
  held_tokens = held_tokens + tonumber(more_tokens)
  held_money = held_money + tonumber(more_money)
end

local verdict = 'ok'
if call.token_budget and tokens + held_tokens >= call.token_budget then
  verdict = 'tokens'
elseif call.money_budget and money + held_money >= call.money_budget then
  verdict = 'money'
else
  used = used + 1
  redis.call('ZADD', window_key, now, call.id)
  redis.call('EXPIRE', window_key, math.ceil(call.window))
  redis.call('ZADD', reservations_key, now + call.reservation_seconds, call.reservation)
end
return { verdict, used, leaves_in(0), tokens, money }
