Rate limiter thoughts

Requirements: limit each API key per minute, return 429 with Retry-After.
Use a token bucket in Redis with an atomic Lua script because it handles bursts and keeps the check to one round trip.
If Redis is down we fail open for reads and fail closed for login endpoints.
