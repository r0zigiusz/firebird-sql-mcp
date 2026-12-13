#!/usr/bin/env bash
# Run on the Firebird server AFTER each restore of a replica (e.g. a nightly gbak restore from production):
# 1) grants SELECT to the MCP user (grants live inside the database file, so a restore wipes them),
# 2) switches the replica to read-only mode (no writes possible, not even for SYSDBA).
#
# One-time (account in security2.fdb / security3.fdb, shared by the server):
#   gsec -user SYSDBA -password "$SYSDBA_PASS" -add MCP_READER -pw '<strong password>'
# Generate grants.sql first: tools/dump_schema.py → tools/generate_grants.py.
#
# Usage: SYSDBA_PASS=... ./prepare_replica.sh /var/lib/firebird/data/employee-RO.fdb [more files...]
set -euo pipefail
: "${SYSDBA_PASS:?Set SYSDBA_PASS}"
FB_BIN="${FB_BIN:-/opt/firebird/bin}"
MARKER="${REPLICA_MARKER:--RO}"
DIR="$(cd "$(dirname "$0")" && pwd)"
GRANTS="$DIR/grants.sql"

for DB in "$@"; do
  case "$DB" in
    *"$MARKER"*) ;;
    *) echo "REFUSED: $DB does not contain the replica marker '$MARKER'" >&2; exit 1 ;;
  esac
  echo "== $DB"
  "$FB_BIN/gfix" -user SYSDBA -password "$SYSDBA_PASS" -mode read_write "$DB"
  "$FB_BIN/isql" -user SYSDBA -password "$SYSDBA_PASS" -q -i "$GRANTS" "localhost:$DB"
  "$FB_BIN/gfix" -user SYSDBA -password "$SYSDBA_PASS" -mode read_only "$DB"
  echo "   grants applied, read-only mode on"
done
