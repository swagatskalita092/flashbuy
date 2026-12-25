"""Virtual waiting room: a Redis FIFO that drip-feeds buyers into checkout.

Overall design
--------------
Even with SELECT FOR UPDATE, ten thousand concurrent checkout transactions
still mean ten thousand connections, lock waits, and query planning on
Postgres. Most of those buyers cannot win a unit anyway. The waiting room
moves the stampede to Redis: joining a sorted set is cheap, and a background
loop admits only N buyers per second into the real checkout path.

If the admission rate is **too high**, we are back to slamming Postgres,
locks pile up and checkouts time out, which is the original problem. If it
is **too low**, the sale feels frozen: stock sits unused while people wait,
and impatient clients retry (which is why join is rate-limited). Tune N so
checkout latency stays healthy, not so every ticket is admitted instantly.

Why a sorted set (not a list)
-----------------------------
Each product has a sorted set scored by a monotonic join sequence (INCR).
That is FIFO without depending on wall clocks. ZRANK is O(log N) for "what
place am I?", which a LIST would answer with LPOS (O(N)). Admission is
ZRANGE of the lowest scores, then ZREM, still logarithmic, still atomic
enough per ticket for this demo.
"""

from __future__ import annotations

import json
import os
import uuid

from redis.asyncio import Redis

from app.admission_leader import leader_epoch_key
from app.metrics import set_queue_depth
from app.redis_client import KEY_PREFIX, redis_key

ADMISSION_BATCH_SIZE = int(os.getenv("ADMISSION_BATCH_SIZE", "20"))
ADMISSION_TOKEN_TTL_SECONDS = int(os.getenv("ADMISSION_TOKEN_TTL_SECONDS", "120"))
ADMISSION_TICK_SECONDS = float(os.getenv("ADMISSION_TICK_SECONDS", "1"))


def _queue_key(product_id: str) -> str:
    """One FIFO per product so a hot SKU does not starve behind another sale."""
    return redis_key("wait", "q", product_id)


def _ticket_key(ticket_id: str) -> str:
    """Ticket metadata lives outside the set so status still works after admission."""
    return redis_key("wait", "ticket", ticket_id)


def _token_key(token: str) -> str:
    """The capability checkout actually checks; TTL is the 'complete it now' window."""
    return redis_key("wait", "token", token)


def _products_key() -> str:
    """Set of product ids that currently have waiters, so the sweeper need not SCAN."""
    return redis_key("wait", "products")


def _seq_key(product_id: str) -> str:
    """Monotonic score source, safer FIFO than timestamp if two joins share a ms."""
    return redis_key("wait", "seq", product_id)


def admission_channel(ticket_id: str) -> str:
    """Pub/sub channel for one ticket: flashbuy:admission:{ticket_id}.

    Pub/sub, not another key the client polls: a GET on a key is still N
    round trips per second from N waiters. PUBLISH wakes only the subscriber
    for this ticket, once, when the admission loop actually grants a token.
    """
    return redis_key("admission", ticket_id)


def admission_event_payload(ticket_id: str, token: str) -> str:
    """JSON body pushed on the ticket channel and sent as one SSE data line."""
    return json.dumps(
        {
            "ticket_id": ticket_id,
            "admitted": True,
            "admission_token": token,
            "expires_in_seconds": ADMISSION_TOKEN_TTL_SECONDS,
        }
    )


async def join_queue(redis: Redis, product_id: str, buyer_id: str) -> dict:
    """Enqueue a buyer and return ticket_id plus 1-based position.

    A new ticket is always created. Rate limiting, not this function, is what
    stops someone from buying every slot in line. Position is ZRANK+1 after
    ZADD so the caller sees the line including themselves.
    """
    ticket_id = str(uuid.uuid4())
    score = await redis.incr(_seq_key(product_id))
    mapping = {
        "ticket_id": ticket_id,
        "product_id": product_id,
        "buyer_id": buyer_id,
        "status": "waiting",
    }
    pipe = redis.pipeline()
    pipe.hset(_ticket_key(ticket_id), mapping=mapping)
    pipe.zadd(_queue_key(product_id), {ticket_id: score})
    pipe.sadd(_products_key(), product_id)
    await pipe.execute()
    rank = await redis.zrank(_queue_key(product_id), ticket_id)
    position = (rank + 1) if rank is not None else 1
    depth = await redis.zcard(_queue_key(product_id))
    set_queue_depth(product_id, int(depth))
    return {
        "ticket_id": ticket_id,
        "product_id": product_id,
        "buyer_id": buyer_id,
        "position": position,
        "admitted": False,
        "admission_token": None,
    }


async def get_ticket_status(redis: Redis, ticket_id: str) -> dict | None:
    """Current place in line, or admission token if the drip-feed already picked them.

    Position is recomputed from the live set so we do not store a stale
    'you are #3' while two people ahead were admitted.
    """
    data = await redis.hgetall(_ticket_key(ticket_id))
    if not data:
        return None

    product_id = data["product_id"]
    token = data.get("admission_token") or None
    admitted = data.get("status") == "admitted"
    if admitted and token:
        still_valid = await redis.exists(_token_key(token))
        if not still_valid:
            return {
                "ticket_id": ticket_id,
                "product_id": product_id,
                "buyer_id": data["buyer_id"],
                "position": None,
                "admitted": False,
                "admission_token": None,
                "admission_expired": True,
            }
        return {
            "ticket_id": ticket_id,
            "product_id": product_id,
            "buyer_id": data["buyer_id"],
            "position": 0,
            "admitted": True,
            "admission_token": token,
            "admission_expired": False,
        }

    rank = await redis.zrank(_queue_key(product_id), ticket_id)
    position = (rank + 1) if rank is not None else None
    return {
        "ticket_id": ticket_id,
        "product_id": product_id,
        "buyer_id": data["buyer_id"],
        "position": position,
        "admitted": False,
        "admission_token": None,
        "admission_expired": False,
    }


# KEYS[1] = fencing epoch key
# ARGV[1] = epoch this caller believes is current
# ARGV[2] = batch size per product
# ARGV[3] = admission token TTL seconds
# ARGV[4] = Redis key prefix (flashbuy:)
#
# The GET of the epoch and every ZRANGE/SET/HSET/ZREM/PUBLISH happen in this
# one script. A Python-level "if epoch matches: then admit" would recreate
# the freeze-between-check-and-write gap.
_ADMIT_WITH_EPOCH_LUA = """
local expected = ARGV[1]
local current = redis.call("GET", KEYS[1])
if current == false or tostring(current) ~= tostring(expected) then
  return -1
end

local n = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])
local prefix = ARGV[4]
local products_key = prefix .. "wait:products"
local product_ids = redis.call("SMEMBERS", products_key)
local admitted = 0

for _, product_id in ipairs(product_ids) do
  local qkey = prefix .. "wait:q:" .. product_id
  local ticket_ids = redis.call("ZRANGE", qkey, 0, n - 1)
  for j, ticket_id in ipairs(ticket_ids) do
    local tkey = prefix .. "wait:ticket:" .. ticket_id
    local payload = redis.call("HGETALL", tkey)
    if #payload == 0 then
      redis.call("ZREM", qkey, ticket_id)
    else
      local map = {}
      for k = 1, #payload, 2 do
        map[payload[k]] = payload[k + 1]
      end
      local time = redis.call("TIME")
      local token = redis.sha1hex(
        ticket_id .. ":" .. tostring(current) .. ":" .. tostring(j) .. ":"
        .. time[1] .. ":" .. time[2]
      )
      local token_body = cjson.encode({
        ticket_id = ticket_id,
        product_id = map["product_id"],
        buyer_id = map["buyer_id"],
      })
      redis.call("SET", prefix .. "wait:token:" .. token, token_body, "EX", ttl)
      redis.call("HSET", tkey, "status", "admitted", "admission_token", token)
      redis.call("ZREM", qkey, ticket_id)
      redis.call(
        "PUBLISH",
        prefix .. "admission:" .. ticket_id,
        cjson.encode({
          ticket_id = ticket_id,
          admitted = true,
          admission_token = token,
          expires_in_seconds = ttl,
        })
      )
      admitted = admitted + 1
    end
  end
  if redis.call("ZCARD", qkey) == 0 then
    redis.call("SREM", products_key, product_id)
  end
end
return admitted
"""


async def admit_waiting_buyers(
    redis: Redis,
    batch_size: int | None = None,
    *,
    epoch: int,
) -> int:
    """Pop up to N waiters per product and hand each a short-lived token.

    N is a valve on Postgres load, not a fairness tweak: each admitted buyer
    is about to run SELECT FOR UPDATE. Tokens expire so someone who walks
    away does not occupy a checkout slot forever; they must re-join.

    epoch is the fencing token from this tick's hold_admission_leadership.
    If it does not match the current leader epoch, this returns -1 and writes
    nothing (stale leader after a freeze, not an error). An empty queue still
    returns 0.
    """
    n = batch_size if batch_size is not None else ADMISSION_BATCH_SIZE
    return int(
        await redis.eval(
            _ADMIT_WITH_EPOCH_LUA,
            1,
            leader_epoch_key(),
            str(epoch),
            str(n),
            str(ADMISSION_TOKEN_TTL_SECONDS),
            KEY_PREFIX,
        )
    )


async def peek_admission_token(redis: Redis, token: str) -> dict | None:
    """Read a token without consuming it (checkout retries before a successful reserve)."""
    raw = await redis.get(_token_key(token))
    if not raw:
        return None
    return json.loads(raw)


async def consume_admission_token(redis: Redis, token: str) -> None:
    """Remove a used token from Redis.

    This alone does not stop one admission from buying twice, because parallel
    requests can read the token before it is deleted. orders.admission_token,
    which is unique, does.
    """
    await redis.delete(_token_key(token))


async def count_live_admission_tokens(redis: Redis) -> int:
    """Count unused, unexpired tokens via SCAN (not KEYS) of wait:token:*.

    This is the number of buyers who have been drip-fed into checkout but have
    not redeemed yet. It grows toward admission_batch * TTL when the queue is
    deep and holders wait before POSTing /checkout.
    """
    pattern = redis_key("wait", "token", "*")
    counted = 0
    cursor = 0
    while True:
        cursor, keys = await redis.scan(cursor=cursor, match=pattern, count=400)
        counted += len(keys)
        if cursor == 0:
            break
    return counted
