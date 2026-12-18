#!/bin/sh
# Finder, Terminal, and the native app share one project-local entry point.
set -eu
cd "$(dirname "$0")/.."
KARAHIME_PROJECT_ROOT=$PWD
export KARAHIME_PROJECT_ROOT
. scripts/runtime_env.sh
action=${1:-status}
format=${2:-}
case "$action" in status|start|stop|install|open) ;; *) printf 'Unknown launcher action.\n' >&2; exit 2 ;; esac
case "$format" in ''|--json) ;; *) printf 'Unknown launcher option.\n' >&2; exit 2 ;; esac

emit_uninstalled() {
  setup_kind=${1:-first}
  if [ "$setup_kind" = first ] && { [ -f data/tools/setup-state.previous.json ] || [ -f data/tools/setup-state.json ]; }; then
    setup_kind=update
  fi
  if [ "$format" = --json ]; then
    printf '{"status":"not_installed","installed":false,"port":8080,"setup":{"kind":"%s"},"message":"Run install.command or use KaraHime.app to install the required components."}\n' "$setup_kind"
  else
    printf 'KaraHime: not installed. Run install.command or use KaraHime.app.\n'
  fi
}

emit_installing() {
  if [ "$format" = --json ]; then
    printf '{"status":"installing","installed":false,"message":"Installation is already in progress."}\n'
  else
    printf 'KaraHime: installation is already in progress.\n'
  fi
}

run_install() {
  mkdir -p data/controller
  umask 077
  # Keep the inode: the kernel releases this lock on exit, including crashes.
  # Lock before opening the setup log, so a second installer cannot truncate it.
  (
    if ! /usr/bin/lockf -s -t 0 9; then
      emit_installing
      exit 2
    fi
    : > data/controller/setup.log
    chmod 600 data/controller/setup.log
    if ! sh scripts/setup.sh > data/controller/setup.log 2>&1; then
      if [ "$format" = --json ]; then
        printf '{"status":"error","installed":false,"error":"setup_failed","message":"Installation failed. See data/controller/setup.log."}\n'
      else
        printf 'KaraHime installation failed. See data/controller/setup.log.\n' >&2
      fi
      exit 1
    fi
  ) 9>data/controller/setup.lock
}

if [ "$action" = status ] && [ -f data/controller/setup.lock ]; then
  if /usr/bin/lockf -s -k -t 0 data/controller/setup.lock /usr/bin/true; then
    :
  else
    lock_status=$?
    if [ "$lock_status" -eq 75 ]; then
      emit_installing
      exit 0
    fi
  fi
fi

if [ "$action" != install ] && runtime_arch_changed; then
  if [ "$format" = --json ] || [ "$action" = status ] || [ "$action" = stop ]; then
    emit_uninstalled update
    exit 0
  fi
  run_install || exit $?
fi

if [ "$action" = status ] || [ "$action" = stop ]; then
  if [ ! -x .venv/bin/python ]; then
    emit_uninstalled
    exit 0
  fi
elif [ "$action" = install ]; then
  run_install || exit $?
  action=status
# Check locked packages at launch, while keeping periodic status checks lightweight.
elif [ ! -x .venv/bin/python ] || ! uv sync $KARAHIME_UV_SYNC_ARGS --check --inexact >/dev/null 2>&1 \
    || ! .venv/bin/python -c 'from karoki.launcher import ServiceManager; raise SystemExit(not ServiceManager().installed())' 2>/dev/null; then
  # An existing healthy room can be adopted without reinstalling or restarting.
  if [ -x .venv/bin/python ]; then
    already_running=$(.venv/bin/python -c 'from karoki.launcher import ServiceManager; print(ServiceManager().status()["status"])' 2>/dev/null || true)
  else
    already_running=not_installed
  fi
  if [ "$already_running" != running ]; then
    if [ "$format" != --json ]; then
      run_install || exit $?
    else
      if [ "$already_running" = not_installed ] && [ -x .venv/bin/python ]; then
        # Status includes the installation history and required resource download size.
        action=status
      elif [ -x .venv/bin/python ] && [ "$already_running" = stopped ]; then
        emit_uninstalled update
        exit 0
      else
        emit_uninstalled
        exit 0
      fi
    fi
  fi
fi
if [ "$action" = status ] && [ "$format" = --json ]; then
  # A broken or relocated virtual environment can fail even before status.
  # Preserve structured launcher errors; otherwise offer the installer.
  if response=$(.venv/bin/python -m karoki.launcher status --json); then
    printf '%s\n' "$response"
  elif [ -n "$response" ]; then
    printf '%s\n' "$response"
    exit 1
  else
    emit_uninstalled
  fi
  exit 0
fi
exec .venv/bin/python -m karoki.launcher "$action" ${format:+"$format"}
