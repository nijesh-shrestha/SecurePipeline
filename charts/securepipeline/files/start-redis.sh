#!/bin/sh
set -eu

: "${REDIS_GATEWAY_PASSWORD:?REDIS_GATEWAY_PASSWORD must be set}"
: "${REDIS_AGENT_PASSWORD:?REDIS_AGENT_PASSWORD must be set}"

umask 077
acl_file="${REDIS_ACL_FILE:-/tmp/securepipeline-users.acl}"
redis_port="${REDIS_PORT:-6379}"
gateway_hash="$(printf '%s' "$REDIS_GATEWAY_PASSWORD" | sha256sum | awk '{print $1}')"
agent_hash="$(printf '%s' "$REDIS_AGENT_PASSWORD" | sha256sum | awk '{print $1}')"

{
  printf 'user default off\n'
  printf 'user gateway on #%s ~github:webhook:* ~pr:queue ~agent:session:* &agent:events +ping +select +eval +set +del +expire +hset +lpush +rpop +publish +subscribe +unsubscribe\n' "$gateway_hash"
  printf 'user agent on #%s ~pr:* ~lock:pr-review:* ~agent:session:* ~cache:diff:* ~auth:* &agent:events +ping +select +eval +set +get +del +expire +pexpireat +hset +publish +subscribe +unsubscribe +lpush +llen +brpop +xgroup +xadd +xreadgroup +xautoclaim +xack +incr +ttl +xpending +xclaim +type +rpop +scan\n' "$agent_hash"
} > "$acl_file"

unset REDIS_GATEWAY_PASSWORD REDIS_AGENT_PASSWORD
exec redis-server --port "$redis_port" --appendonly yes --aclfile "$acl_file"
