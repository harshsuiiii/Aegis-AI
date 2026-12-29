#!/bin/sh
# Run only inside the rehearsal Postgres container with writers idle.
set -eu
umask 077
export PGUSER=aegis
work=$(mktemp -d)
target="restore_$(date +%s)_$$"
created=false
cleanup() {
    if [ "$created" = true ]; then dropdb "$target"; fi
    rm -f "$work/demo.dump"
    rmdir "$work"
}
trap cleanup EXIT
signature() {
    # Include all public tables, even empty tables. Emit only counts and checksums.
    psql -XAt -v ON_ERROR_STOP=1 -d "$1" <<'SQL'
SELECT format(
  'SELECT %L, count(*), md5(coalesce(string_agg(to_jsonb(t)::text, chr(10) ORDER BY to_jsonb(t)::text),'''')) FROM public.%I t',
  tablename, tablename)
FROM pg_tables WHERE schemaname='public' ORDER BY tablename
\gexec
SQL
}
before=$(signature aegis)
test -n "$before"
pg_dump -Fc -d aegis -f "$work/demo.dump"
createdb -T template0 "$target"
created=true
pg_restore --single-transaction --exit-on-error -d "$target" "$work/demo.dump"
after=$(signature "$target")
test "$before" = "$after"
test "$(psql -XAt -d "$target" -c 'select version_num from alembic_version')" = 0009
test "$(psql -XAt -d "$target" -c 'select count(*) from evaluation_results')" -ge 10
printf 'Restored migration 0009 and matched all %s public tables in a separate database.\n' "$(printf '%s\n' "$after" | wc -l)"
