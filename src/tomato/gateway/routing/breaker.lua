-- Adds one result to a breaker and returns its new state.
-- All breakers are fields of one hash, so a worker can read them in one go.
local call = {
  name = ARGV[1], result = ARGV[2], window = tonumber(ARGV[3]), min_failures = tonumber(ARGV[4]),
  failure_rate = tonumber(ARGV[5]), cooldown = tonumber(ARGV[6]), max_cooldown = tonumber(ARGV[7]),
  probes_to_close = tonumber(ARGV[8]), max_in_a_row = tonumber(ARGV[9]),
}
local BUCKETS = 6

-- The clock of Redis is the same for every worker.
local time = redis.call('TIME')
local now = tonumber(time[1]) + tonumber(time[2]) / 1000000

local raw = redis.call('HGET', KEYS[1], call.name)
local state = raw and cjson.decode(raw) or { counts = {}, version = 0 }
local version = state.version + 1

local function open(cooldown)
  state = { cooldown = cooldown, open_until = now + cooldown, successes = 0 }
end

if state.open_until then
  -- A result before the cooldown is over comes from a call that began earlier.
  if now >= state.open_until then
    if call.result ~= 'ok' then
      open(math.min(state.cooldown * 2, call.max_cooldown))
    else
      state.successes = state.successes + 1
      if state.successes >= call.probes_to_close then
        state = { counts = {} }
      end
    end
  end
elseif call.result == 'broken' then
  open(call.cooldown)
else
  -- Counts are kept per slice of the window, so that old ones drop out bit by bit.
  local slice = math.floor(now / (call.window / BUCKETS))
  local counts, ok, failed = {}, 0, 0
  state.counts[tostring(slice)] = state.counts[tostring(slice)] or { 0, 0 }
  local current = state.counts[tostring(slice)]
  local column = call.result == 'ok' and 1 or 2
  current[column] = current[column] + 1
  for key, count in pairs(state.counts) do
    if tonumber(key) > slice - BUCKETS then
      counts[key] = count
      ok, failed = ok + count[1], failed + count[2]
    end
  end
  state.counts = counts
  state.in_a_row = call.result == 'ok' and 0 or (state.in_a_row or 0) + 1
  local too_many = failed >= call.min_failures and failed / (ok + failed) >= call.failure_rate
  if too_many or state.in_a_row >= call.max_in_a_row then
    open(call.cooldown)
  end
end

-- Replies can overtake each other, so a worker needs to know which one is newer.
state.version = version
local encoded = cjson.encode(state)
redis.call('HSET', KEYS[1], call.name, encoded)
-- A breaker that nobody uses disappears by itself.
local ttl = math.ceil(call.window + 2 * call.max_cooldown)
redis.call('HEXPIRE', KEYS[1], ttl, 'FIELDS', 1, call.name)
return encoded
