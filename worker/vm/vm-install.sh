#!/bin/bash
# vm-install.sh - install or update the sandbox-worker VM on the local libvirt host (25th round).
# Install (VM does not exist): fetches the current worker-branch files from the public
# GitHub repo into a temporary directory (mktemp -d, removed via trap on exit - only the
# VM images persist on the host), replaces the user-data placeholders, generates the
# initial passwords, renders the user-data, builds a NoCloud seed ISO (volid cidata +
# user-data + meta-data, genisoimage/xorriso) in the temp dir, runs virt-install in a
# SINGLE phase (--import + seed disk, no --cloud-init) with
# --events on_reboot=restart,on_poweroff=destroy,on_crash=restart and then WAITS over the
# serial console until cloud-init finished AND the first power_state reboot happened;
# only then the initial values are printed (VM fully ready) and the seed disk is detached
# again (live+config). --domain is optional: without it the endpoint placeholder stays
# and the relay endpoint is set after the boot via the vmadmin UI (agent reads the
# endpoint file first).
# Why no --cloud-init: with --cloud-init virt-install is a TWO-phase install
# (virtinst install/installer.py: requires_postboot_xml_changes() is True when
# has_cloudinit(), and _alter_bootconfig sets on_reboot="destroy" on the LIVE initial
# XML; _create_guest starts the live domain with that initial XML). The power_state
# reboot then destroyed the VM (observed in the 26th round). Single-phase --import keeps
# live == persistent == final XML with our --events values (virt-install(1) --events).
# Readiness wait (install) AND update run EXCLUSIVELY over the vmadmin API in the VM
# (GET /admin/api/state, POST /admin/api/update with base64 files; Basic admin auth) -
# NO serial console access at all in this script (31st round): the serial console is a
# single session and a parallel virt-manager console view breaks console-based access
# ("Active console session exists for this domain"). NO relay API access either
# (no POST /jobs, no /files). The VM reaches the public repo itself only via cloud-init;
# updates ship files base64-encoded to /tmp/vm-update in the VM (temporary) and install
# them via the API (sudo install, daemon-reload, restarts).
# Self-update: the script compares its own sha256 with the repo copy
# ($RAW_BASE/vm/vm-install.sh; raw.githubusercontent.com serves raw file bytes, GitHub REST
# contents API download_url) and replaces itself by default (opt-out: --no-self-update).
# Image paths default to the libvirt default pool directory, read at runtime from the
# libvirt config (virsh pool-dumpxml default -> <target><path>, libvirt formatstorage.html;
# persistent definition /etc/libvirt/storage/default.xml). The documented standard
# /var/lib/libvirt/images (virtinst _preferred_default_pool_path) is only the dry-run
# fallback when no libvirt is reachable.
# No root and no sudo needed on the host: libvirt access through the daemon socket
# (libvirt group, Arch Wiki), volume creation through the storage pool API (virtinst
# build_vol_install with backing_store) and the cloud-init seed ISO in the virtinst user
# scratchdir when /var/lib/libvirt/boot is not writable (make_scratchdir).
# Sources: virt-install(1) (--noautoconsole, --console pty,target_type=serial,
# --events on_poweroff/on_reboot/on_crash), virtinst install/installer.py
# (requires_postboot_xml_changes/_alter_bootconfig on_reboot=destroy/_create_guest),
# libvirt formatdomain.html (on_* lifecycle events), cloud-init NoCloud datasource docs
# (seed ISO: volume label cidata + files user-data and meta-data, genisoimage -output
# seed.iso -volid cidata -joliet -rock user-data meta-data),
# virsh(1) (console [--force] [--safe], pool-dumpxml, net-dhcp-leases network [mac],
# vol-info/vol-delete vol-name-or-key-or-path, domrename requires an inactive domain),
# libvirt formatstorage.html (pool <target><path>), libvirt vsh-table.c (lease table
# prints a dividing line after the header - the data row is not line 2), cloud-init CLI
# reference (status --wait; exit 0 ok, 1 crash, 2 recoverable errors), cloud-init boot
# stages (status --wait blocks external scripts until done), cloud-init internal files
# (/var/lib/cloud/instance/boot-finished is the last file cloud-init creates), kernel
# sysctl docs (/proc/sys/kernel/random/boot_id changes exactly once per boot), cloud-init
# power_state (once per instance, after all other config modules), agetty(8) --autologin,
# systemd-run(1) --on-active, mktemp(1), base64(1), sha256sum(1), timeout(1),
# kernel random(4) (/dev/urandom), GitHub REST contents API (raw download URLs).
# German output, English comments/variables (PEP 8 convention, 18th round).
set -euo pipefail
# virsh/virt-install output is gettext-translated (libvirt ships .mo catalogs, e.g. de);
# under a non-C locale "virsh domstate" prints e.g. "laufend" instead of "running" and
# parsing breaks (observed 27th round). Force the C locale for all host tools; this
# script's own messages stay German.
export LC_ALL=C

VM_NAME="sandbox-worker"
LIBVIRT_URI="qemu:///system"
DISK=""      # default: <libvirt default pool>/sandbox-worker.qcow2 (resolved at runtime)
BACKING=""   # default: <libvirt default pool>/Arch-Linux-x86_64-cloudimg.qcow2
DISK_GB="64"
MEM_MIB="8192"
VCPUS="4"
USER_DATA=""
RAW_BASE="https://raw.githubusercontent.com/Ramb0N05/agent-sandbox-relay/worker"
DOMAIN=""
WORKER_TOKEN=""
ADMIN_PW=""
RECREATE=0
ASSUME_YES=0
DRY_RUN=0
UPDATE_ONLY=0
RESET_ADMIN_PW=""
SELF_UPDATE=1   # default: self-update against the repo copy; opt-out with --no-self-update
WORKDIR=""
VM_USER="worker"
ORIG_ARGS=()
SEED_ISO=""
SELF_PATH=""   # absolute path of $0, resolved in main (used by the self-update)
VM_IP=""       # set by wait_vm_ready_api (DHCP lease of the VM)
LOG_FILE=""    # extra log sink via --log-file
LOG_SINKS=()   # active log files (init_log)

# repo files fetched to the VM (name in repo); all downloads stay in the temp dir


# 53rd round: npm-Style (npmlog/gauge/supports-color, Quellen 223-225): alle Ausgaben auf
# STDERR (npmlog schreibt nach stderr, gauge ebenfalls); Farben nur wenn stderr ein TTY ist,
# NO_COLOR nicht gesetzt, TERM != dumb; FORCE_COLOR erzwingt, CI=true deaktiviert den Balken.
# Log-Level wie npm --loglevel: silent|error|warn|info (Default info; silent unterdrueckt alles).
LOGLEVEL="info"
TTY=0
if [ -t 2 ]; then TTY=1; fi
COLOR=0
if [ "$TTY" -eq 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; then
  COLOR=1
fi
if [ -n "${FORCE_COLOR:-}" ]; then
  case "$FORCE_COLOR" in 0|false|no) COLOR=0 ;; *) COLOR=1 ;; esac
fi
[ "${CI:-}" = "true" ] && TTY=0   # npm: progress nur wenn nicht CI (docs.npmjs.com config "progress")
if [ "$COLOR" -eq 1 ]; then
  C_OK=$'\e[32m'; C_WARN=$'\e[33m'; C_ERR=$'\e[31m'; C_PHASE=$'\e[1m'; C_HOT=$'\e[1;31m'; C_OFF=$'\e[0m'
  C_HEAD=$'\e[35m'   # npmlog prefixStyle: magenta
  C_LVL_INFO=$'\e[32m'; C_LVL_WARN=$'\e[30;43m'; C_LVL_ERR=$'\e[1;31m'  # warn=black-on-yellow, error=red bold (npmlog addLevel-Styles)
else
  C_OK=""; C_WARN=""; C_ERR=""; C_PHASE=""; C_HOT=""; C_OFF=""; C_HEAD=""; C_LVL_INFO=""; C_LVL_WARN=""; C_LVL_ERR=""
fi
# terminal size for the pinned status bar (apt: GetTerminalSize via TIOCGWINSZ on stdout;
# without a tty apt prints plain lines - we draw no bar at all then)
ROWS=24; COLS=80
if [ "$TTY" -eq 1 ]; then
  ROWS="$(tput lines 2>/dev/null || echo 24)"; COLS="$(tput cols 2>/dev/null || echo 80)"
  case "$ROWS" in (*[!0-9]*|"") ROWS=24 ;; esac
  case "$COLS" in (*[!0-9]*|"") COLS=80 ;; esac
fi
[ "$COLS" -lt 40 ] && COLS=40

log_line() {
  local line f
  line="[$(date '+%Y-%m-%d %H:%M:%S')] $*"
  for f in "${LOG_SINKS[@]}"; do
    printf '%s\n' "$line" >> "$f" 2>/dev/null || true
  done
}

init_log() {
  local ts
  ts="$(date +%Y%m%d-%H%M%S)"
  LOG_SINKS+=("/tmp/vm-install-$ts.log")
  if touch /var/log/vm-install.log 2>/dev/null; then
    LOG_SINKS+=("/var/log/vm-install.log")
  else
    printf 'Hinweis: /var/log/vm-install.log nicht beschreibbar (kein root) - nur /tmp-Log.\n' >&2
  fi
  if [ -n "$LOG_FILE" ]; then
    if touch "$LOG_FILE" 2>/dev/null; then
      LOG_SINKS+=("$LOG_FILE")
    else
      printf 'Hinweis: --log-file %s nicht beschreibbar - ignoriert.\n' "$LOG_FILE" >&2
    fi
  fi
}

bar_total=0 bar_done=0 bar_label="" spin_i=0
SPINNER="⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"  # gauge brailleSpinner (github.com/npm/gauge releases: brailleSpinner theme)
bar_setup() {
  # 48th round: beim Start Konsole leeren (clear + home), sonst ueberschreibt der
  # Balken die bestehende Konsolenausgabe
  if [ "$TTY" -eq 1 ]; then
    printf '\033[2J\033[H' >&2   # clear screen + cursor home
  fi
  # apt-style: pin the status bar on the LAST terminal row via a VT100 scroll region
  # (DECSTBM \033[1;N r on rows 1..ROWS-1). Normal output scrolls inside the region,
  # the bar row stays put. Debian/apt apt-pkg/install-progress.cc SetupTerminalScrollArea()
  # (save cursor \0337, set region, restore \0338, move up \033[1A).
  [ "$TTY" -eq 1 ] && [ "$ROWS" -ge 4 ] || return 0
  printf '\033[1;%dr' "$((ROWS - 1))" >&2
}
bar_teardown() {
  # 48th round: am Ende NICHT \033[J (das loescht die gesamte sichtbare Konsole inkl.
  # Log-Zeilen + Initialwerte). Nur Scroll-Region zuruecksetzen und die Balken-Zeile
  # selbst leeren (\r + \033[2K clear-line), Cursor darunter auf neue Zeile.
  [ "$TTY" -eq 1 ] && [ "$ROWS" -ge 4 ] || return 0
  printf '\033[1;%dr\033[%d;1H\r\033[2K\n' "$ROWS" "$ROWS" >&2
}
_render_line() {
  # 53rd round gauge-Style (github.com/npm/gauge): Spinner + [bar] + pct auf der gepinnten
  # letzten Zeile; Breite = tty.columns - 1; bar █/░; Spinner Braille ⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏; nur bei TTY.
  local label="$1" bw pct filled pad line sp
  bw=$((COLS - 16))
  [ "$bw" -lt 10 ] && bw=10
  pct=0; filled=0
  if [ "$bar_total" -gt 0 ]; then
    pct=$((bar_done * 100 / bar_total))
    filled=$((bar_done * bw / bar_total))
  fi
  [ "$filled" -gt "$bw" ] && filled=$bw
  pad=""
  [ "$filled" -gt 0 ] && pad="$(printf '█%.0s' $(seq 1 $filled))"
  while [ ${#pad} -lt "$bw" ]; do pad="${pad}░"; done
  sp="${SPINNER:$((spin_i % ${#SPINNER})):1}"
  line="$sp [${pad}] $(printf '%3d%%' "$pct")  ${label}"
  # Zeile auf COLS-1 kuerzen (gauge: tty.columns - 1), damit nichts wrappt
  while [ ${#line} -gt $((COLS - 1)) ]; do line="${line%?}"; done
  if [ "$TTY" -eq 1 ] && [ "$ROWS" -ge 4 ]; then
    printf '\0337\033[%d;1H\r%s\0338' "$ROWS" "$line" >&2
  fi
  return 0
}
bar() {
  # global status bar (pinned bottom row): bar <done> <total> <label>
  local done="$1" total="$2" label="$3" pct=0
  bar_done="$done"; bar_total="$total"; bar_label="$label"
  [ "$total" -gt 0 ] && pct=$((done * 100 / total))
  _render_line "$label"
  log_line "PROGRESS: $done/$total ($pct%%) $label"
  return 0
}
subbar() {
  # small sub-bar for sub-processes (downloads) on the same pinned row, 20 chars wide
  local pct="$1" label="$2" filled pad line
  filled=$((pct * 20 / 100))
  pad=""
  [ "$filled" -gt 0 ] && pad="$(printf '█%.0s' $(seq 1 $filled))"
  while [ ${#pad} -lt 20 ]; do pad="${pad}░"; done
  line="[${pad}] $(printf '%3d%%' "$pct")  ${label}"
  while [ ${#line} -lt $((COLS - 1)) ]; do line="${line} "; done
  if [ "$TTY" -eq 1 ] && [ "$ROWS" -ge 4 ]; then
    printf '\0337\033[%d;1H\r%s\0338' "$ROWS" "$line" >&2
  fi
  log_line "SUBBAR: $pct%% $label"
  [ "$pct" -ge 100 ] && _render_line "$bar_label"   # main bar redraws after sub-bar
  return 0
}
bar_nl() { :; }    # bar lives on its own pinned row - nothing to close on the text line
spin_tick() {
  # gauge pulse(): Braille-Spinner auf der gepinnten Zeile (npm-Style)
  local label="$1"
  spin_i=$(( (spin_i + 1) % 10 ))
  _render_line "$label"
  return 0
}
spin_clear() { :; }

_lvl_ok() {
  # npm --loglevel: silent > error > warn > info
  case "$LOGLEVEL" in
    silent) return 1 ;;
    error)  [ "$1" = "ERR" ] || return 1 ;;
    warn)   [ "$1" = "ERR" ] || [ "$1" = "WARN" ] || return 1 ;;
  esac
  return 0
}
die() { log_line "FEHLER: $1"; bar_nl; spin_clear; if _lvl_ok ERR; then printf '%s%s%s %s%s%s\n%s\n' "$C_HEAD" "vm-install" "$C_OFF" "$C_LVL_ERR" "ERR!" "$C_OFF" "$1" >&2; fi; exit 1; }
info() { bar_nl; log_line "INFO: $1"; if _lvl_ok INFO; then printf '%s%s%s %s%s%s\n%s\n' "$C_HEAD" "vm-install" "$C_OFF" "$C_LVL_INFO" "info" "$C_OFF" "$1" >&2; fi; }
warn() { bar_nl; log_line "WARN: $1"; if _lvl_ok WARN; then printf '%s%s%s %s%s%s\n%s\n' "$C_HEAD" "vm-install" "$C_OFF" "$C_LVL_WARN" "WARN" "$C_OFF" "$1" >&2; fi; }
hot()  { bar_nl; log_line "HOT: $1";  if _lvl_ok WARN; then printf '%s%s%s %s%s%s\n%s\n' "$C_HEAD" "vm-install" "$C_OFF" "$C_LVL_WARN" "WARN" "$C_OFF" "$1" >&2; fi; }

need_cmd() { command -v "$1" >/dev/null 2>&1 || die "benötigtes Werkzeug fehlt: $1 (pacman -S $1 oder Paket nachtragen)"; }

gen_password() {
  # alphanumeric (fits every placeholder rule: no colon, no whitespace, printable ASCII)
  # read a fixed amount first, then filter: tr|head would break under pipefail
  # (head closes early, tr dies with SIGPIPE, set -o pipefail aborts the script)
  local raw
  raw="$(head -c 512 /dev/urandom | tr -dc 'A-Za-z0-9')"
  [ "${#raw}" -ge 24 ] || die "Zufallsausgabe zu kurz (unerwartet, Kernel-random(4))"
  printf '%s' "${raw:0:24}"
}

usage() {
  cat <<'EOF'
vm-install.sh - create or update the sandbox-worker VM (Warten+Update nur über die vmadmin-API, kein Relay-API-Zugriff)

  --vm-name NAME         libvirt-Name der VM (Default: sandbox-worker)
  --connect URI          libvirt-URI (Default: qemu:///system)
  --disk PATH            Overlay-qcow2 (Default: <libvirt-Default-Pool>/sandbox-worker.qcow2,
                         Pfad wird zur Laufzeit aus virsh pool-dumpxml default gelesen).
                         Eigenes Verzeichnis: virt-install verwaltet unbekannte Verzeichnisse
                         als automatisch angelegten dir-Pool; Volumes entstehen nur über
                         die Storage-Pool-API.
  --backing PATH         Basisimage (Default: <libvirt-Default-Pool>/Arch-Linux-x86_64-cloudimg.qcow2
                         - Pfad des Arch-Cloud-Images im Default-Pool; realen Pfad bei Bedarf
                         angeben). Muss für den QEMU-Laufzeitbenutzer lesbar sein (0644 genügt).
  --disk-gb N            Overlay-Größe in GiB (Default: 64)
  --memory MIB           RAM in MiB (Default: 8192)
  --vcpus N              vCPUs (Default: 4)
  --user-data PATH       optional: gerenderte user-data zusätzlich dauerhaft unter PATH ablegen
                         (Default: nur temporär im Skript-Tempverzeichnis; dauerhaft bleiben
                         nur die Images)
  --domain URL           Relay-Endpoint (optional; ohne Angabe bleibt der Platzhalter in der
                         Konfiguration, das Endpoint lässt sich nach dem Boot über die
                         vmadmin-UI setzen; beim Update übernimmt das Skript den laufenden
                         Endpoint der VM, falls konfiguriert)
  --worker-token TOKEN   Worker-Token für die Erstinstallation (optional; sonst nach dem Boot
                         über die vmadmin-UI setzen, der Agent läuft solange mit dem
                         Konstanten-Fallback und bekommt 401)
  --admin-password PW    vmadmin-Passwort (Installation: sonst wird eines generiert;
                         Update: bleibt unberührt, Hash liegt in der VM)
  --raw-base URL         Repo-Quelle (Default: raw.githubusercontent.com, Branch worker)
  --no-self-update       Self-Update abschalten (Standard: AN - vor dem Lauf sha256 des
                         Skripts mit der Repo-Kopie vm/vm-install.sh vergleichen; bei
                         Abweichung die Datei durch die Repo-Version ersetzen, Backup
                         inklusive, und mit den Original-Argumenten neu starten)
  --recreate             bestehende VM verwerfen und neu anlegen (LÖSCHT ALLE VM-DATEN)
  --yes                  Bestätigungen abkürzen
  --dry-run              download/render/show only; nothing is created or changed
  --update               nur Update der LAUFENDEN VM per vmadmin-API (POST /admin/api/update);
                         kein Recreate, VM bleibt erhalten (braucht --admin-password oder die
                         gespeicherte Passwort-Datei)
  --reset-admin-password PW   vmadmin-Passwort der laufenden VM zuruecksetzen (ohne altes
                         Passwort, nur vom Host-Gateway via POST /admin/api/password/reset);
                         VM bleibt erhalten; das Passwort wird nirgendwo gespeichert/auslesbar
                         abgelegt (nur sha256-Hash in der VM)
  --loglevel L           silent|error|warn|info (Default info; npm --loglevel-Verhalten)
  --log-file PATH        zusaetzliches Logfile (neben /tmp/vm-install-<ts>.log und
                         /var/log/vm-install.log, falls beschreibbar)
  -h | --help            diese Hilfe

Ohne Root nutzbar: Zugang über den libvirt-Socket (Mitgliedschaft in der Gruppe
libvirt, Arch Wiki "Libvirt"), Volume-Anlage über den Storage-Pool (libvirtd
erzeugt die Datei), Löschung über virsh vol-delete. VM-Benutzer in der VM: worker.
Bestehende VM umbenennen: virsh domrename (nur im ausgeschalteten Zustand, virsh(1)).
EOF
}

parse_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --vm-name) VM_NAME="${2:?--vm-name braucht einen Wert}"; shift 2 ;;
      --connect) LIBVIRT_URI="${2:?--connect braucht einen Wert}"; shift 2 ;;
      --disk) DISK="${2:?--disk braucht einen Wert}"; shift 2 ;;
      --backing) BACKING="${2:?--backing braucht einen Wert}"; shift 2 ;;
      --disk-gb) DISK_GB="${2:?--disk-gb braucht einen Wert}"; shift 2 ;;
      --memory) MEM_MIB="${2:?--memory braucht einen Wert}"; shift 2 ;;
      --vcpus) VCPUS="${2:?--vcpus braucht einen Wert}"; shift 2 ;;
      --user-data) USER_DATA="${2:?--user-data braucht einen Wert}"; shift 2 ;;
      --domain) DOMAIN="${2:?--domain braucht einen Wert}"; shift 2 ;;
      --worker-token) WORKER_TOKEN="${2:?--worker-token braucht einen Wert}"; shift 2 ;;
      --admin-password) ADMIN_PW="${2:?--admin-password braucht einen Wert}"; shift 2 ;;
      --raw-base) RAW_BASE="${2:?--raw-base braucht einen Wert}"; shift 2 ;;
      --no-self-update) SELF_UPDATE=0; shift ;;
      --recreate) RECREATE=1; shift ;;
      --yes) ASSUME_YES=1; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      --update) UPDATE_ONLY=1; shift ;;                       # 53: nur Update der laufenden VM, kein Recreate
      --reset-admin-password) RESET_ADMIN_PW="${2:?--reset-admin-password braucht einen Wert}"; shift 2 ;;
      --loglevel) LOGLEVEL="${2:?--loglevel braucht einen Wert}"; case "$LOGLEVEL" in silent|error|warn|info) ;; *) die "--loglevel: silent|error|warn|info" ;; esac; shift 2 ;;
      --log-file) LOG_FILE="${2:?--log-file braucht einen Wert}"; shift 2 ;;
      -h|--help) usage; exit 0 ;;
      *) die "unbekannte Option: $1 (siehe --help)" ;;
    esac
  done
}

virsh_cmd() { LC_ALL=C virsh --connect "$LIBVIRT_URI" "$@"; }

vm_exists() { virsh_cmd dominfo "$VM_NAME" >/dev/null 2>&1; }

check_libvirt_access() {
  # fail early with a clear message when the socket refuses the connection
  virsh_cmd uri >/dev/null 2>&1 || die "kein Zugriff auf $LIBVIRT_URI.
Lösung: als root ausführen oder den eigenen Nutzer in die Gruppe libvirt aufnehmen
(Mitglieder haben passwortlosen Zugriff auf den RW-Socket, Arch Wiki \"Libvirt\")."
}

default_pool_path() {
  # libvirt pool XML carries the directory in <target><path>...</path></target>
  # (libvirt formatstorage.html); the persistent definition is /etc/libvirt/storage/default.xml
  virsh_cmd pool-dumpxml default 2>/dev/null | tr -d '\n' \
    | sed -n 's/.*<target><path>\([^<]*\)<\/path>.*/\1/p'
}

resolve_paths() {
  # image paths default to the libvirt default pool directory read from the libvirt
  # config at runtime; dry-run fallback without libvirt: the documented standard
  # /var/lib/libvirt/images (virtinst _preferred_default_pool_path)
  if [ -n "$DISK" ] && [ -n "$BACKING" ]; then return 0; fi
  local pool=""
  if [ "$DRY_RUN" -eq 0 ] || command -v virsh >/dev/null 2>&1; then
    pool="$(default_pool_path || true)"
  fi
  if [ -z "$pool" ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
      pool="/var/lib/libvirt/images"
      info "Dry-Run: libvirt nicht erreichbar - dokumentierter Standard-Pool-Pfad angenommen: $pool"
    else
      die "kein libvirt-Default-Pool gefunden (virsh --connect $LIBVIRT_URI pool-list).
Default-Pool anlegen: virsh pool-define-as default dir --target <pfad> && virsh pool-build default && virsh pool-start default
oder Pfade explizit angeben: --disk ... --backing ..."
    fi
  else
    info "libvirt-Default-Pool (virsh pool-dumpxml default, <target><path>): $pool"
  fi
  if [ -z "$DISK" ]; then DISK="$pool/sandbox-worker.qcow2"; fi
  if [ -z "$BACKING" ]; then BACKING="$pool/Arch-Linux-x86_64-cloudimg.qcow2"; fi
  info "Image-Pfade: Overlay $DISK, Backing $BACKING"
}

check_self_update() {
  # compare sha256 of this script with the repo copy (raw.githubusercontent.com serves
  # raw file bytes; GitHub REST contents API: download_url = raw.githubusercontent.com/...)
  local remote="$WORKDIR/vm-install.remote.sh"
  if ! curl -fsSL "$RAW_BASE/vm/vm-install.sh" -o "$remote"; then
    info "Self-Update-Check: Repo-Kopie nicht erreichbar ($RAW_BASE/vm/vm-install.sh) - übersprungen."
    return 0
  fi
  local remote_sha
  remote_sha="$(sha256sum "$remote" | awk '{print $1}')"
  local self="$SELF_PATH"
  if [ -z "$self" ]; then self="$0"; fi
  if [ ! -f "$self" ]; then
    info "Self-Update-Check: \$0 ist keine Datei (z.B. per pipe ausgeführt) - Remote-sha256: ${remote_sha:0:12}..."
    return 0
  fi
  local local_sha
  local_sha="$(sha256sum "$self" | awk '{print $1}')"
  if [ "$local_sha" = "$remote_sha" ]; then
    info "Self-Update: Skript ist aktuell (sha256 ${local_sha:0:12}...)."
    return 0
  fi
  info "Self-Update: Repo-Version abweichend (lokal ${local_sha:0:12}, remote ${remote_sha:0:12})."
  if [ "$SELF_UPDATE" -eq 1 ]; then
    local bak="$self.bak-$(date +%Y%m%d-%H%M%S)"
    cp -a "$self" "$bak" || die "Backup fehlgeschlagen: $bak"
    install -m 0755 "$remote" "$self" || die "Ersetzen von $self fehlgeschlagen (Rechte?)"
    info "Self-Update: $self durch die Repo-Version ersetzt (sha256 ${remote_sha:0:12}..., Backup: $bak) - starte mit Original-Argumenten neu."
    exec bash "$self" "${ORIG_ARGS[@]}"
  else
    info "Self-Update abgeschaltet (--no-self-update): lokale Datei ${local_sha:0:12}..., Repo ${remote_sha:0:12}... - Unterschied wird ignoriert."
  fi
}

disk_exists() {
  # volume inside a libvirt pool is not visible to an unprivileged caller on disk
  # (pool directory permissions), so ask the daemon as well
  [ -e "$DISK" ] || virsh_cmd vol-info "$DISK" >/dev/null 2>&1
}

resolve_raw_base() {
  # resolve the branch HEAD to a commit SHA first: raw.githubusercontent.com caches
  # branch refs at the edge, so right after a push the branch URL can still serve the
  # OLD content (observed 31st round); commit-SHA raw URLs are immutable. GitHub REST
  # commits API (docs.github.com/en/rest/commits) for a public repo needs no auth.
  need_cmd curl
  WORKDIR="$(mktemp -d)"
  trap 'bar_teardown; rm -rf "$WORKDIR"' EXIT
  local repo_slug ref head_sha
  repo_slug="${RAW_BASE#https://raw.githubusercontent.com/}"
  repo_slug="${repo_slug%/*}"
  ref="${RAW_BASE##*/}"
  if [ "$ref" != "$RAW_BASE" ] && [ -n "$repo_slug" ]; then
    head_sha="$(curl -fsSL "https://api.github.com/repos/$repo_slug/commits/$ref" 2>/dev/null | grep -oE '"sha": *"[0-9a-f]{40}"' | head -1 | grep -oE '[0-9a-f]{40}')" || true
    if [ -n "$head_sha" ]; then
      RAW_BASE="https://raw.githubusercontent.com/$repo_slug/$head_sha"
      log_line "INFO: Repo-HEAD $ref -> Commit $head_sha (immutable raw-URL, kein CDN-Cache)."
    fi
  fi
}

fetch_one() {
  # laedt genau eine Repo-Datei in den Temp-dir (34th round: nur bei Bedarf, nicht pauschal)
  # $1 = Pfad im Repo; Dateiname = Pfad mit / -> _
  local f="$1"
  local target="$WORKDIR/$(printf '%s' "$f" | tr '/' '_')"
  subbar 0 "Download: $f"
  curl -fsSL "$RAW_BASE/$f" -o "$target" || die "Download fehlgeschlagen: $RAW_BASE/$f"
  [ -s "$target" ] || die "leere Datei vom Repo: $f"
  subbar 100 "Download: $f"
  log_line "INFO: geholt: $f -> $target"
}

render_user_data() {
  # two placeholders left (31st round: ttyd has no own password anymore);
  # the worker-token fallback constant stays untouched on purpose
  # 21st round: --domain optional - without it the endpoint placeholder stays in the
  # user-data and the relay endpoint is set via vmadmin after the boot
  [ -n "$ADMIN_PW" ] || ADMIN_PW="$(gen_password)"
  # 54th round: Passwort wird NIRGENDS persistent abgelegt (nur sha256-Hash in der VM)
  fetch_one "cloud-init/sandbox-worker-user-data.yaml"
  local ud
  ud="$(cat "$WORKDIR/cloud-init_sandbox-worker-user-data.yaml")"
  if [ -n "$DOMAIN" ]; then
    ud="${ud//<agent-sandbox-relay-domain>/$DOMAIN}"
  fi
  ud="${ud//<vm-admin-passwort>/$ADMIN_PW}"

  case "$ud" in
    *"<vm-admin-passwort>"*|*"<ttyd-passwort>"*)
      die "Platzhalter nach der Ersetzung noch vorhanden (unerwarteter Repo-Stand)" ;;
  esac
  if [ -n "$DOMAIN" ]; then
    case "$ud" in
      *"<agent-sandbox-relay-domain>"*)
        die "Domain-Platzhalter nach der Ersetzung noch vorhanden (unerwarteter Repo-Stand)" ;;
    esac
  else
    info "Hinweis: kein --domain angegeben - Relay-Endpoint nach dem Boot über die"
    info "vmadmin-UI setzen (Karte Relay-Endpoint; Agent liest die Endpoint-Datei beim Start)."
  fi
  # the temp copy is what virt-install gets; --user-data only adds a persistent copy
  printf '%s' "$ud" > "$WORKDIR/user-data.rendered"
  chmod 600 "$WORKDIR/user-data.rendered"
  if [ -n "$USER_DATA" ] && [ "$DRY_RUN" -eq 0 ]; then
    local target
    target="$(dirname "$USER_DATA")"
    [ -d "$target" ] || die "Zielverzeichnis der user-data existiert nicht: $target"
    if [ -e "$USER_DATA" ]; then
      mv "$USER_DATA" "$USER_DATA.bak-$(date +%Y%m%d-%H%M%S)"
      info "Bestehende user-data gesichert ($USER_DATA.bak-...)."
    fi
    printf '%s' "$ud" > "$USER_DATA"
    chmod 600 "$USER_DATA"
  fi
  if [ -z "$WORKER_TOKEN" ]; then
    info "Hinweis: kein --worker-token angegeben - Worker-Token nach dem Boot über die vmadmin-UI setzen."
  fi
}

# ---------- serial console ----------

vm_running() {
  [ "$(virsh_cmd domstate "$VM_NAME" 2>/dev/null || true)" = "running" ]
}

wait_vm_ready_api() {
  # Polls the vmadmin API INSIDE the VM (GET /admin/api/state, Basic admin) instead of
  # the serial console for the readiness wait. Reason (30th round): the serial console
  # is a SINGLE session - a parallel virt-manager console view makes virsh console fail
  # with "Active console session exists for this domain" or the two sessions kick each
  # other (--force), so console-based polling is unreliable. The host reaches the guest
  # IP directly on the libvirt default NAT network (virbr0; libvirt adds iptables ACCEPT
  # rules for virbr0 INPUT/FORWARD - libvirt firewall/networking docs).
  # Returns 0 when ready, 1 when the API path failed (caller falls back to console).
  command -v curl >/dev/null 2>&1 || return 1
  command -v jq >/dev/null 2>&1 || return 1
  local ip="" tries=0
  while [ $tries -lt 24 ]; do
    vm_running || return 1
    ip="$(vm_ip)"
    if [ -n "$ip" ]; then break; fi
    sleep 5
    tries=$((tries + 1))
  done
  [ -n "$ip" ] || return 1
  VM_IP="$ip"
  local url="http://$ip/admin/api/state" auth="admin:$ADMIN_PW"
  info "VM-IP $ip - polle $url (vmadmin-API) ..."
  local deadline=$((SECONDS + 1200))
  local st="" tsv="" boot_first="" up_first=""
  # phase 1: first API answer -> record boot_id + uptime (vm-admin starts in cloud-init
  # final, so the first answer is normally still the FIRST boot, pre power_state reboot)
  while [ $SECONDS -lt $deadline ]; do
    vm_running || return 1
    st="$(curl -fsS --max-time 10 -u "$auth" "$url" 2>/dev/null)" || true
    if [ -n "$st" ]; then
      tsv="$(printf '%s' "$st" | jq -r '[.boot_id // "", (.uptime_s|tostring)] | @tsv')" || true
      IFS=$'\t' read -r boot_first up_first <<< "$tsv"
      break
    fi
    sleep 3
  done
  [ -n "$boot_first" ] || return 1
  log_line "INFO: erste API-Antwort: boot_id=$boot_first uptime=${up_first}s"
  info "vmadmin-API erreichbar (uptime ${up_first}s). Warte auf cloud-init done + power_state-Neustart + aktive Units ..."
  local rebooted=0 ready=0 polls=0 fails=0 grace_s=60 grace=$((SECONDS + 60)) last_status="" status_line=""
  local bid="" up="" ci="" u_agent="" u_vm="" u_ttyd="" sysr=""
  while [ $SECONDS -lt $deadline ]; do
    vm_running || return 1
    st="$(curl -fsS --max-time 10 -u "$auth" "$url" 2>/dev/null)" || true
    if [ -n "$st" ]; then
      fails=0
      tsv="$(printf '%s' "$st" | jq -r '[.boot_id // "", (.uptime_s|tostring), (.cloud_init // ""), (.agent // ""), (.vm_admin // ""), (.ttyd // ""), (.system_running // "")] | @tsv')" || true
      IFS=$'\t' read -r bid up ci u_agent u_vm u_ttyd sysr <<< "$tsv"
      if [ -n "$bid" ] && [ "$bid" != "$boot_first" ]; then rebooted=1; fi
      if [ -n "$up" ] && [ -n "$up_first" ]; then
        if awk -v a="$up" -v c="$up_first" 'BEGIN{exit !(a+10<c)}'; then rebooted=1; fi
      fi
      if [[ "$ci" == *done* ]] && [ "$u_agent" = "active" ] && [ "$u_vm" = "active" ] && [ "$u_ttyd" = "active" ] \
         && { [ "$sysr" = "running" ] || [ "$sysr" = "degraded" ]; }; then
        ready=1
      fi
      if [ "$rebooted" -eq 1 ] && [ "$ready" -eq 1 ]; then
        log_line "INFO: einsatzbereit: boot_id=$bid cloud_init=$ci agent=$u_agent vm_admin=$u_vm ttyd=$u_ttyd system=$sysr"
        info "VM nach dem power_state-Neustart einsatzbereit (cloud-init done, agent/vm-admin/ttyd aktiv)."
        return 0
      fi
      # safety net: if the reboot already happened before the first API answer, no
      # boot_id change will ever come - but the API says ready; accept after grace
      if [ "$rebooted" -eq 0 ] && [ "$ready" -eq 1 ] && [ "$SECONDS" -gt "$grace" ]; then
        info "WARNUNG: kein boot_id-Wechsel erkannt, aber API meldet ready seit >${grace_s} s - Neustart war vermutlich schon vor dem ersten API-Poll passiert; fahre fort."
        return 0
      fi
    else
      # API nicht erreichbar: beim power_state-Reboot faellt vm-admin kurz aus -
      # 2 aufeinanderfolgende Fehlschlaege = Neustart laeuft -> rebooted frueh erkennen
      fails=$((fails + 1))
      if [ "$fails" -ge 2 ] && [ "$rebooted" -eq 0 ]; then
        rebooted=1
        log_line "INFO: API 2x hintereinander nicht erreichbar - power_state-Neustart erkannt (fails=$fails)"
      fi
    fi
    polls=$((polls + 1))
    status_line="boot_id=${bid:-?} uptime=${up:-?}s cloud_init=${ci:-?} agent=${u_agent:-?} vm_admin=${u_vm:-?} ttyd=${u_ttyd:-?} system=${sysr:-?} rebooted=$rebooted ready=$ready"
    # Terminal nur Indikator; Details (boot_id etc.) ins Log (34./38. Runde)
    spin_tick "Warte auf VM-Status (Poll $polls, rebooted=$rebooted ready=$ready)"
    if [ "$status_line" != "$last_status" ]; then
      spin_clear
      log_line "INFO: Poll $polls: $status_line"
      last_status="$status_line"
    fi
    sleep 2
  done
  spin_clear
  return 1
}

build_seed() {
  # NoCloud seed ISO built locally in the temp dir: volume label cidata with the files
  # user-data and meta-data (cloud-init NoCloud datasource docs). It contains the
  # rendered passwords, so it stays in WORKDIR and is detached after the first boot.
  printf 'instance-id: iid-%s-01\nlocal-hostname: %s\n' "$VM_NAME" "$VM_NAME" > "$WORKDIR/meta-data"
  cp "$WORKDIR/user-data.rendered" "$WORKDIR/user-data"
  chmod 600 "$WORKDIR/user-data" "$WORKDIR/meta-data"
  chmod 755 "$WORKDIR"   # the qemu process must be able to traverse/read the seed ISO
  if command -v genisoimage >/dev/null 2>&1; then
    (cd "$WORKDIR" && genisoimage -quiet -output seed.iso -volid cidata -joliet -rock user-data meta-data)       || die "genisoimage fehlgeschlagen"
  elif command -v xorriso >/dev/null 2>&1; then
    (cd "$WORKDIR" && xorriso -as mkisofs -quiet -o seed.iso -volid cidata -joliet -rock user-data meta-data)       || die "xorriso -as mkisofs fehlgeschlagen"
  else
    die "kein ISO-Tool gefunden - installieren: pacman -S genisoimage (oder xorriso)"
  fi
  chmod 644 "$WORKDIR/seed.iso"
  SEED_ISO="$WORKDIR/seed.iso"
}

detach_seed() {
  # detach the seed disk (vdb) live+config so neither XML references the temp ISO anymore
  if virsh_cmd detach-disk "$VM_NAME" vdb --live --config >/dev/null 2>&1; then
    info "Seed-ISO (vdb) abgehängt (live+config) - die temp-Datei wird beim Beenden entfernt."
  else
    info "WARNUNG: Seed-ISO (vdb) konnte nicht abgehängt werden - manuell: virsh detach-disk $VM_NAME vdb --live --config"
  fi
}

install_vm() {
  render_user_data
  if [ "$DRY_RUN" -eq 1 ]; then
    # a dry run must not require host resources (no backing image, no libvirt)
    if [ ! -e "$BACKING" ]; then
      info "Hinweis: Basisimage fehlt (bei der echten Anlage Pflicht): $BACKING (--backing)"
    fi
    if [ -e "$DISK" ]; then
      info "Hinweis: Overlay existiert bereits: $DISK (echte Anlage bricht hier ab, --recreate für Neu-Anlage)"
    fi
    info "Dry-Run: würde Seed-ISO bauen (genisoimage/xorriso, volid cidata, user-data+meta-data, nur temporaer) und virt-install starten ($MEM_MIB MiB, $VCPUS vCPUs, Disk $DISK_GB GiB auf $DISK, Backing $BACKING, Seed als vdb, --console pty,target_type=serial, --events on_reboot=restart,on_poweroff=destroy,on_crash=restart, einphasig)."
    info "Dry-Run: danach Warten auf cloud-init + power_state-Neustart über die vmadmin-API, dann Seed detach, erst dann Initialwerte."
    print_initial_values
    return 0
  fi
  [ -e "$BACKING" ] || die "Basisimage fehlt: $BACKING (--backing)"
  if disk_exists; then
    die "Overlay existiert bereits: $DISK
cloud-init läuft nur einmal pro Overlay (per-instance); eine Neu-Provisionierung braucht
ein neues Overlay. Neu anlegen mit --recreate (LÖSCHT ALLE DATEN der bestehenden VM)."
  fi
  need_cmd virt-install
  build_seed
  # --noautoconsole: no automatic console connect, virt-install returns (virt-install(1))
  # --console pty,target_type=serial: serial console on a host pty, reachable via
  # "virsh console" (virt-install(1)); the guest runs serial-getty@ttyS0 with
  # agetty --autologin worker (user-data), so the console logs in automatically
  # --events on_reboot=restart,...: virt-install's two-phase install (--cloud-init) sets
  # on_reboot=destroy on the LIVE xml (virtinst installer.py _alter_bootconfig), which
  # destroyed the VM at the power_state reboot (26th round). Single-phase --import keeps
  # live == persistent XML with these events, so the reboot really restarts the VM.
  # the seed ISO goes in as a second readonly virtio disk (vdb); NoCloud finds it by the
  # cidata volume label on any block device
  # size+backing_store make virtinst create the volume through the parent storage pool
  # (build_vol_install), so no direct write access to the pool directory is needed
  virt-install \
    --connect "$LIBVIRT_URI" \
    --name "$VM_NAME" \
    --memory "$MEM_MIB" --vcpus "$VCPUS" \
    --cpu host-model \
    --machine q35 \
    --osinfo archlinux \
    --import \
    --disk "path=$DISK,size=$DISK_GB,format=qcow2,bus=virtio,backing_store=$BACKING" \
    --disk "path=$SEED_ISO,device=disk,bus=virtio,format=raw,readonly=on" \
    --network network=default,model=virtio \
    --graphics none \
    --console pty,target_type=serial \
    --events on_reboot=restart,on_poweroff=destroy,on_crash=restart \
    --memballoon none \
    --controller usb,model=none \
    --noautoconsole
  bar 4 6 "Warte auf cloud-init + Reboot + Bereitschaft (vmadmin-API)"
  info "VM angelegt. Warte auf Einsatzbereitschaft über die vmadmin-API ..."
  wait_vm_ready_api || die "vmadmin-API meldet nicht einsatzbereit (Timeout). Debug: vmadmin-UI http://<ip>/admin (Login admin), ttyd-Terminal, virsh console $VM_NAME (manuell)."
  spin_clear
  detach_seed
  bar 5 6 "Seed detached, Initialwerte" 
  local ip="${VM_IP:-}"
  if [ -z "$ip" ]; then
    info "Warte auf DHCP-Lease (Netzwerk default) ..."
    local tries=0
    while [ $tries -lt 24 ]; do
      ip="$(vm_ip)"
      if [ -n "$ip" ]; then break; fi
      sleep 5
      tries=$((tries + 1))
    done
    if [ -z "$ip" ]; then
      info "Keine DHCP-Lease innerhalb von 120 s gefunden (virsh net-dhcp-leases default)."
      info "IP später nachschlagen: virsh net-dhcp-leases default"
    fi
  fi
  print_initial_values "$ip"
  bar 6 6 "Fertig (Neu-Anlage)"
}

vm_ip() {
  # MAC from domiflist, then the matching lease row
  # (net-dhcp-leases takes the MAC as an argument; columns: expiry date, time,
  # MAC, protocol, IP/prefix, hostname, client id - so the IP is field 5)
  # match the MAC instead of counting lines: vshTable prints a header, then a
  # dividing line, then the data rows (libvirt vsh-table.c) - the data row is
  # line 3, not line 2
  local mac
  mac="$(virsh_cmd domiflist "$VM_NAME" 2>/dev/null | awk '/network/ {print $NF; exit}')" || true
  [ -n "$mac" ] || return 0
  virsh_cmd net-dhcp-leases default "$mac" 2>/dev/null \
    | awk -v m="$mac" 'index($0, m) {sub(/\/.*/, "", $5); print $5; exit}'
}

print_initial_values() {
  local ip="${1:-}"
  info ""
  info "================ Initialwerte (bitte notieren) ================"
  if [ -n "$ip" ]; then info "VM-IP (DHCP):        $ip"; fi
  if [ -n "$ip" ]; then info "Terminal (ttyd):     http://$ip:7681/ (in vmadmin eingebettet, Login $VM_USER)"; fi
  info "vmadmin-Passwort:   $ADMIN_PW   (Login admin; bitte in der UI ändern)"
  if [ -n "$ip" ]; then info "vmadmin-UI:         http://$ip/admin"; fi
  if [ -n "$WORKER_TOKEN" ]; then
    info "Worker-Token:       im Agent eingebaut (Datei vor Konstante: nach Boot über vmadmin aenderbar)"
  else
    info "Worker-Token:       nicht gesetzt - über die vmadmin-UI setzen (Karte Einstellungen)"
  fi
  if [ -n "$DOMAIN" ]; then
    info "Relay-Endpoint:     $DOMAIN (in der user-data gesetzt)"
  else
    info "Relay-Endpoint:     Platzhalter - über die vmadmin-UI setzen (Karte Relay-Endpoint)"
  fi
  info "Konsole:             virsh --connect $LIBVIRT_URI console $VM_NAME (Autologin $VM_USER)"
  info "==============================================================="
  if [ "$DRY_RUN" -eq 1 ]; then
    info "Dry-Run: die gerenderte user-data liegt nur im Temporärverzeichnis, es wird nichts geschrieben."
  else
    info "Die Passwörter stehen im Klartext in dieser Ausgabe"
    if [ -n "$USER_DATA" ]; then
      info "sowie in $USER_DATA (0600); Datei nach dem Boot nach Bedarf löschen."
    else
      info "(die user-data liegt nur temporär, nichts wurde dauerhaft gespeichert)."
    fi
    info "Passwörter nach dem Boot in der vmadmin-UI ändern."
  fi
}

# ---------- update path (serial console only, no relay API) ----------

render_agent() {
  # agent file: replace the placeholder endpoint only if it is still in there
  # 21st round: --domain optional - without it the placeholder stays; the agent
  # reads the endpoint file first (written by vmadmin POST /admin/api/endpoint)
  fetch_one "files/agent-sandbox-agent"
  local agent="$WORKDIR/files_agent-sandbox-agent"
  if grep -q '<agent-sandbox-relay-domain>' "$agent"; then
    if [ -n "$DOMAIN" ]; then
      local content
      content="$(cat "$agent")"
      content="${content//<agent-sandbox-relay-domain>/$DOMAIN}"
      printf '%s' "$content" > "$WORKDIR/agent.rendered"
      info "Domain-Platzhalter im Agent ersetzt (Endpoint $DOMAIN)."
    else
      cp "$agent" "$WORKDIR/agent.rendered"
      info "Kein --domain und kein laufender Endpoint in der VM - Platzhalter bleibt."
      info "Relay-Endpoint über die vmadmin-UI setzen (Karte Relay-Endpoint); der"
      info "Agent liest die Endpoint-Datei beim Start."
    fi
  else
    cp "$agent" "$WORKDIR/agent.rendered"
    info "Agent enthält bereits eine echte Domain - bleibt unberührt (Initialwert)."
  fi
}



update_vm() {
  local state
  state="$(virsh_cmd domstate "$VM_NAME" 2>/dev/null || true)"
  if [ "$state" != "running" ]; then
    die "VM ist nicht gestartet (Zustand: ${state:-unbekannt}). Erst starten:
  virsh --connect $LIBVIRT_URI start $VM_NAME"
  fi
  # Update laeuft ueber die vmadmin-API und braucht das vmadmin-Login (admin)
  if [ -z "$ADMIN_PW" ]; then
    die "Update-Pfad braucht --admin-password <vmadmin-Login-Passwort>.
Das vmadmin-Passwort steht in der Initialwerte-Ausgabe der Anlage oder laesst sich in der VM aendern (vmadmin-UI)."
  fi
  need_cmd curl
  need_cmd jq
  bar 1 4 "Update: Status lesen"
  local ip="" tries=0
  while [ $tries -lt 24 ]; do
    ip="$(vm_ip)"
    if [ -n "$ip" ]; then break; fi
    sleep 5
    tries=$((tries + 1))
  done
  [ -n "$ip" ] || die "Keine DHCP-Lease innerhalb von 120 s (virsh net-dhcp-leases default)."
  VM_IP="$ip"
  local url="http://$ip/admin/api/state" auth="admin:$ADMIN_PW"
  log_line "INFO: VM-IP $ip - lese Status ueber vmadmin-API ($url) ..."
  local st
  st="$(curl -fsS --max-time 10 -u "$auth" "$url" 2>/dev/null)" \
    || die "vmadmin-API nicht erreichbar (http://$ip/admin/api/state, Login admin mit --admin-password). vm-admin aktiv? VM laeuft? Falsches Passwort?"
  if [ -z "$DOMAIN" ]; then
    local ep
    ep="$(printf '%s' "$st" | jq -r '.endpoint // empty')" || true
    case "$ep" in
      ""|*"<agent-sandbox-relay-domain>"*) ;;
      *) DOMAIN="$ep"; log_line "INFO: laufender Relay-Endpoint aus der VM uebernommen: $DOMAIN" ;;
    esac
  fi
  bar 2 4 "Update anstossen (laeuft in der VM)"
  # Update-Routine laeuft vollstaendig in der VM (vmadmin run_vm_update: Holt die Dateien
  # selbst aus dem Repo, installiert, startet neu); nur ein kleines Trigger-JSON.
  local body="{}"
  if [ -n "$DOMAIN" ]; then
    body="$(jq -n --arg d "$DOMAIN" '{domain: $d}')"
  fi
  local resp
  resp="$(curl -fsS --max-time 180 -u "$auth" -H "Content-Type: application/json" \
    -d "$body" "http://$ip/admin/api/update")" \
    || die "POST /admin/api/update fehlgeschlagen (http://$ip/admin/api/update, leere Antwort = vmadmin neu gestartet?)"
  printf '%s' "$resp" | jq -e '.ok == true' >/dev/null || die "Update von vmadmin abgelehnt: $resp"
  bar 3 4 "Warte auf Agent-Neustart"
  sleep 5
  local tries2=0 agent_state=""
  while [ $tries2 -lt 12 ]; do
    st="$(curl -fsS --max-time 10 -u "$auth" "$url" 2>/dev/null)" || true
    agent_state="$(printf '%s' "$st" | jq -r '.agent // "?"')" || true
    if [ "$agent_state" = "active" ]; then break; fi
    spin_tick "Agent-Status: $agent_state"
    sleep 5
    tries2=$((tries2 + 1))
  done
  spin_clear
  bar 4 4 "Update fertig"
  if [ "$agent_state" = "active" ]; then
    info "Update abgeschlossen: agent aktiv (vmadmin laeuft ab naechstem Boot neu). Worker-Token und Admin-Hash unveraendert."
  else
    warn "agent meldet '$agent_state' - Journal in der vmadmin-UI (http://$ip/admin, Seite Dienste/Verlauf)."
  fi
  log_line "INFO: Update fertig, agent=$agent_state. Dateien lagen nur in /tmp/vm-update (VM, temporaer)."
}
confirm_recreate() {
  # VMM-Hinweis ganz zuerst, dann die recreate-Warnung rot+fett, dann die Abfrage
  warn "Falls die VM in virt-manager geöffnet ist: bitte das VM-Fenster JETZT schliessen - beim Destroy/Undefine mit offenem Fenster kann das virt-manager-GUI einfrieren (bekannte Upstream-Bugs)."
  hot "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
  hot "! --recreate LÖSCHT ALLE DATEN DER VM (Overlay wird gelöscht)!"
  hot "! Betroffen: $DISK"
  hot "! Alles in der VM (Dateien, Jobs-Results, Konfiguration) ist weg."
  hot "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
  [ "$ASSUME_YES" -eq 1 ] && return 0
  local answer
  printf 'Weiter? Wort "ja" eingeben: '
  read -r answer
  [ "$answer" = "ja" ] || die "abgebrochen"
}

delete_disk() {
  # volume deletion without root: the daemon deletes pool volumes
  # (virsh vol-delete takes a vol-name-or-key-or-path); fall back to rm for
  # overlays outside any pool that the invoking user owns
  if virsh_cmd vol-delete "$DISK" >/dev/null 2>&1; then
    return 0
  fi
  rm -f -- "$DISK" || true
  if disk_exists; then
    die "Overlay konnte nicht gelöscht werden: $DISK
(virsh vol-delete und rm sind gescheitert - Dateirechte prüfen.)"
  fi
}

main() {
  ORIG_ARGS=("$@")
  case "$0" in
    /*) SELF_PATH="$0" ;;
    *)  SELF_PATH="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")" ;;
  esac
  parse_args "$@"
  init_log
  bar_setup
  # 53rd round: reine Host-Aktionen ohne VM-Lebenszyklus zuerst
  # 54th round: das Passwort wird NIRGENDS gespeichert/auslesbar abgelegt (nur sha256-Hash
  # in der VM) - Reset ohne altes Passwort nur vom Host-Gateway moeglich:
  if [ -n "$RESET_ADMIN_PW" ]; then
    need_cmd virsh
    check_libvirt_access
    vm_exists || die "VM $VM_NAME existiert nicht - Reset braucht eine laufende VM"
    local _st; _st="$(virsh_cmd domstate "$VM_NAME" 2>/dev/null || true)"
    [ "$_st" = "running" ] || die "VM ist nicht gestartet (Zustand: ${_st:-unbekannt}) - erst starten: virsh --connect $LIBVIRT_URI start $VM_NAME"
    local _ip="" _t=0
    while [ $_t -lt 24 ]; do
      _ip="$(vm_ip)"; [ -n "$_ip" ] && break; sleep 5; _t=$((_t + 1))
    done
    [ -n "$_ip" ] || die "keine DHCP-Lease (virsh net-dhcp-leases default)"
    need_cmd curl; need_cmd jq
    # Reset OHNE altes Passwort nur vom Host-Gateway (virbr0 192.168.122.1) erlaubt (vmadmin-Guard)
    curl -fsS --max-time 15 -X POST "http://$_ip/admin/api/password/reset" -H 'Content-Type: application/json' \
      -d "$(jq -n --arg p "$RESET_ADMIN_PW" '{new: $p}')" >/dev/null \
      || die "Passwort-Reset fehlgeschlagen (http://$_ip/admin/api/password/reset vom Host aus; VM-IP $_ip)"
    info "vmadmin-Passwort zurueckgesetzt (VM $_ip). Wird nirgendwo gespeichert - nur der sha256-Hash liegt in der VM; Reset ohne altes Passwort nur vom Host-Gateway (192.168.122.1)."
    return 0
  fi
  log_line "START: $SELF_PATH ${ORIG_ARGS[*]} (dry=$DRY_RUN recreate=$RECREATE)"
  resolve_raw_base
  bar 1 6 "Repo-HEAD aufgeloest, Dateien bei Bedarf"
  if [ "$DRY_RUN" -eq 0 ]; then
    need_cmd virsh
    check_libvirt_access
    resolve_paths
    bar 2 6 "Pfade aufgeloest"
    check_self_update
    bar 3 6 "Selbst-Update geprueft"
  else
    resolve_paths
    info "Dry-Run: Self-Update-Check würde sha256(\$0) mit $RAW_BASE/vm/vm-install.sh vergleichen (kein Schreiben)."
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    if command -v virsh >/dev/null 2>&1 && vm_exists; then
      if [ "$RECREATE" -eq 1 ]; then
        info "Dry-Run: VM $VM_NAME existiert - mit --recreate würde sie verworfen (virsh destroy falls laufend, dann undefine + Overlay löschen: $DISK) und danach neu angelegt (Install-Pfad)."
        return 0
      fi
      info "Dry-Run: VM $VM_NAME existiert - es würde der Update-Pfad über die vmadmin-API laufen (POST /admin/api/update, keine serielle Konsole, keine Relay-API)."
      render_agent
      return 0
    fi
    info "Dry-Run: keine VM-Anlage, keine Änderung an Bestehendem."
    install_vm
    return 0
  fi
  if [ "$UPDATE_ONLY" -eq 1 ]; then
    # 53rd round: reines Update der laufenden VM, kein Recreate
    [ "$DRY_RUN" -eq 0 ] || { info "Dry-Run: wuerde nur die laufende VM $VM_NAME per vmadmin-API updaten (POST /admin/api/update)."; return 0; }
    vm_exists || die "VM $VM_NAME existiert nicht - --update braucht eine bestehende VM"
    update_vm  # 54th round: ohne gespeicherte Passwort-Datei -> --admin-password angeben
    info "Update der VM $VM_NAME abgeschlossen (VM bleibt erhalten)."
    return 0
  fi
  if vm_exists; then
    if [ "$RECREATE" -eq 1 ]; then
      confirm_recreate
      # virsh(1): "undefine" on a RUNNING domain converts it to a transient domain
      # WITHOUT stopping it - the transient keeps holding the disk, so virt-install's
      # path_in_use check then fails with "already in use by other guests" (observed
      # 27th round). Therefore: destroy first (immediate stop; data loss was confirmed
      # with --recreate), then undefine, then delete the volume.
      local rstate
      rstate="$(virsh_cmd domstate "$VM_NAME" 2>/dev/null || true)"
      # Hat virt-manager die serielle Konsole der VM offen, haengt sein GUI beim
      # Destroy/Undefine (bekannte virt-manager-Bugs). virsh(1): console --force beendet
      # bestehende Konsolen-Sessions - wir trennen die Session vor dem Destroy, damit das
      # VMM-Fenster nicht einfriert. (Kein Datenzugriff ueber die Konsole, nur Session-Kick.)
      virsh_cmd console "$VM_NAME" --force </dev/null >/dev/null 2>&1 || true
      info "Konsolen-Session der VM getrennt (virsh console --force), falls eine bestand."
      if [ -n "$rstate" ] && [ "$rstate" != "shut off" ]; then
        info "VM ist '$rstate' - virsh destroy (sofortiges Beenden, virsh(1) destroy)."
        virsh_cmd destroy "$VM_NAME" || die "virsh destroy fehlgeschlagen"
      fi
      virsh_cmd undefine "$VM_NAME" || die "virsh undefine fehlgeschlagen"
      delete_disk
      info "Alte VM verworfen, Overlay gelöscht - Neu-Anlage läuft."
      install_vm
    else
      info "VM $VM_NAME existiert - Update-Pfad (vmadmin-API, POST /admin/api/update)."
      update_vm
    fi
  else
    install_vm
  fi
}

main "$@"
