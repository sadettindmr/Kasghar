#!/bin/bash
# Kasghar tek imajı: gömülü PostgreSQL + uygulama.
# DATABASE_URL dışarıdan verilirse gömülü PostgreSQL açılmaz; yalnızca uygulama çalışır.
# Kalıcı veriler tek volume'dedir: /data/postgres/<sürüm>, /data/app (ayarlar), /data/fulltext.
set -euo pipefail

APP_USER=appuser
as() { local u=$1; shift; setpriv --reuid="$u" --regid="$u" --init-groups "$@"; }
# arka planda: işlev alt kabuk açar ve sinyaller ulaşmazdı; setpriv doğrudan çağrılır (exec ile yerini programa bırakır)
PG_RUN=(setpriv --reuid=postgres --regid=postgres --init-groups)
APP_RUN=(setpriv --reuid="$APP_USER" --regid="$APP_USER" --init-groups)

install -d -o "$APP_USER" -g "$APP_USER" "$DATA_DIR" "$FULLTEXT_DIR"
if [ -n "${EXPORT_DIR_CONTAINER:-}" ]; then mkdir -p "$EXPORT_DIR_CONTAINER"; chown "$APP_USER:$APP_USER" "$EXPORT_DIR_CONTAINER" 2>/dev/null || true; fi

pg_pid="" app_pid=""
if [ -z "${DATABASE_URL:-}" ]; then
  PGBIN=/usr/lib/postgresql/$PG_MAJOR/bin
  PGDATA=/data/postgres/$PG_MAJOR
  SOCK=/run/postgresql
  install -d -o postgres -g postgres -m 755 "$SOCK"
  install -d -o postgres -g postgres -m 755 /data/postgres
  if [ ! -s "$PGDATA/PG_VERSION" ]; then
    if [ -n "$(ls -A /data/postgres 2>/dev/null | grep -v "^$PG_MAJOR$" || true)" ]; then
      echo "Bu volume'deki veritabanı başka bir PostgreSQL sürümüne ait: $(ls /data/postgres). Eski imajla yedek alıp (Admin > Yedekleme) yeni volume'e geri yükleyin." >&2
      exit 1
    fi
    echo "Veritabanı oluşturuluyor…"
    install -d -o postgres -g postgres -m 700 "$PGDATA"
    as postgres "$PGBIN/initdb" -D "$PGDATA" -U kasghar --encoding=UTF8 --locale=C.UTF-8 --auth-local=trust --auth-host=reject >/dev/null
  fi
  chown postgres:postgres "$PGDATA"; chmod 700 "$PGDATA"
  rm -f "$PGDATA/postmaster.pid"   # konteyner zorla kapatıldıysa kalan kilit (aynı volume'ü iki konteyner kullanmamalı)

  # Bellek: konteynerin sınırına göre (PG_* ile değiştirilebilir)
  total_kb=$(awk '/MemTotal/{print $2}' /proc/meminfo)
  lim=$(cat /sys/fs/cgroup/memory.max 2>/dev/null || echo max)
  if [[ "$lim" =~ ^[0-9]+$ ]] && (( lim / 1024 < total_kb )); then total_kb=$(( lim / 1024 )); fi
  mb=$(( total_kb / 1024 ))
  clamp() { local v=$1; (( v < $2 )) && v=$2; (( v > $3 )) && v=$3; echo "$v"; }
  shared=${PG_SHARED_BUFFERS:-$(clamp $(( mb / 8 )) 128 1024)MB}
  cache=${PG_CACHE:-$(clamp $(( mb / 3 )) 256 8192)MB}
  work=${PG_WORK_MEM:-$(clamp $(( mb / 250 )) 8 32)MB}
  maint=${PG_MAINTENANCE_MEM:-$(clamp $(( mb / 32 )) 64 256)MB}
  par=${PG_PARALLEL:-$(clamp $(( $(nproc) / 2 )) 1 4)}
  # dynamic_shared_memory_type=sysv: paralel sorgular /dev/shm'nin 64 MB sınırına takılmaz
  "${PG_RUN[@]}" "$PGBIN/postgres" -D "$PGDATA" -c listen_addresses= -c unix_socket_directories="$SOCK" \
    -c shared_buffers="$shared" -c effective_cache_size="$cache" -c work_mem="$work" -c maintenance_work_mem="$maint" \
    -c max_parallel_workers_per_gather="$par" -c max_parallel_workers="${PG_MAX_PARALLEL:-8}" \
    -c max_parallel_maintenance_workers="$par" -c random_page_cost=1.1 -c max_wal_size=2GB \
    -c dynamic_shared_memory_type=sysv -c log_min_messages=fatal &
  pg_pid=$!
  until "$PGBIN/pg_isready" -q -h "$SOCK" -U kasghar -d postgres; do
    kill -0 "$pg_pid" 2>/dev/null || { echo "PostgreSQL başlatılamadı." >&2; exit 1; }
    sleep 0.5
  done
  if ! "$PGBIN/psql" -qAt -h "$SOCK" -U kasghar -d postgres -c "SELECT 1 FROM pg_database WHERE datname = 'kasghar'" | grep -q 1; then
    "$PGBIN/createdb" -h "$SOCK" -U kasghar kasghar
  fi
  export DATABASE_URL="postgresql:///kasghar?host=$SOCK&user=kasghar"
fi

stop() {
  trap - TERM INT
  [ -n "$app_pid" ] && kill -TERM "$app_pid" 2>/dev/null && wait "$app_pid" 2>/dev/null
  [ -n "$pg_pid" ] && kill -INT "$pg_pid" 2>/dev/null && wait "$pg_pid" 2>/dev/null   # SIGINT: hızlı, düzgün kapanış
  exit "${1:-0}"
}
trap 'stop 0' TERM INT

cd /app
HOME=/home/$APP_USER "${APP_RUN[@]}" uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log &
app_pid=$!
set +e
if [ -n "$pg_pid" ]; then wait -n "$app_pid" "$pg_pid"; else wait "$app_pid"; fi
code=$?
stop "$code"
