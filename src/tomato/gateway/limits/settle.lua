-- Replaces a reservation with the real cost.
-- The reservation can be removed only once, so sending this again changes nothing.
local spent_key, reservations_key = KEYS[1], KEYS[2]
if redis.call('ZREM', reservations_key, ARGV[1]) == 0 then
  return 0
end
redis.call('HINCRBY', spent_key, 'prompt_tokens', ARGV[2])
redis.call('HINCRBY', spent_key, 'completion_tokens', ARGV[3])
redis.call('HINCRBY', spent_key, 'micro_inr', ARGV[4])
return 1
