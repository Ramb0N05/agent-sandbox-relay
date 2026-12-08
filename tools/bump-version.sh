#!/bin/sh
# Gemeinsames semver-Bump-Skript fuer BEIDE Komponenten (lebt nur im Cache-Repo):
#   relayadmin: kanon main, VERSION-Datei = relay/VERSION
#   vmadmin:    kanon worker, VERSION-Datei = VERSION (Repo-Root)
# Die VERSION-Datei ist die EINZIGE Wahrheit fuer die Version; das Skript aendert
# ausschliesslich diese Datei. Laufzeit liest nur die VERSION-Datei
# (relay: config.version() liest relay/VERSION; vmadmin: /etc/vmadmin.version, das
#  cloud-init/run_vm_update aus der Repo-VERSION-Datei schreiben).
#
# Aufruf: tools/bump-version.sh <VERSION-datei> [level] [tag]
#   level (default patch): major | minor | patch | prerelease | release
#   tag: pre-release-Kennung fuer prerelease (default: dev bzw. vorhandener tag)
#
# Regeln = SemVer 2.0.0 (semver.org, Quelle 208) + node-semver inc()-Levels (npm,
# Quelle 209); bump-my-version/bump2version (Quelle 210) sind die etablierten
# Werkzeuge derselben Regeln - dieses Skript implementiert sie dependency-free in
# POSIX sh, damit das Cache-Repo self-contained bleibt.
#   major/minor/patch: Kern inkrementieren, niedrigere auf 0 setzen, pre (-...)
#     und build (+...) verwerfen  (semver.org §6-8: patch bei Bugfix; minor++ mit
#     patch=0; major++ mit minor=patch=0)
#   release: nur pre-Tag verwerfen (1.2.3-rc.1 -> 1.2.3)
#   prerelease [tag]: ohne pre: X.Y.(Z+1)-<tag>.0  (node-semver: inc('1.2.3','prerelease','beta')
#     -> 1.2.4-beta.0); mit pre und gleichem tag: letzte numerische Kennung
#     inkrementieren (beta.2 -> beta.3), sonst .0 anhaengen (beta -> beta.0);
#     mit anderem tag: pre durch <tag>.0 ersetzen
#   build-Metadaten (+...) werden bei jedem Bump verworfen (semver.org §10: fuer
#     die Rangfolge ohnehin ignoriert)
set -eu

file="${1:?usage: bump-version.sh <VERSION-datei> [major|minor|patch|prerelease|release] [tag]}"
level="${2:-patch}"
tag="${3:-}"

[ -f "$file" ] || { echo "VERSION-Datei fehlt: $file" >&2; exit 1; }
v="$(tr -d '[:space:]' < "$file")"

# offizielle semver-Regex (semver.org) in POSIX-ERE (grep -E; ohne (?:...) Gruppen)
SEMVER_RE='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-((0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*)(\.(0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*))*))?(\+([0-9a-zA-Z-]+(\.[0-9a-zA-Z-]+)*))?$'
printf '%s' "$v" | grep -Eq "$SEMVER_RE" || { echo "keine gueltige semver-Version in $file: '$v'" >&2; exit 1; }

v="${v%%+*}"                 # build-Metadaten abschneiden (werden verworfen)
core="${v%%-*}"
pre=""
case "$v" in *-*) pre="${v#*-}" ;; esac
x="${core%%.*}"; rest="${core#*.}"; y="${rest%%.*}"; z="${rest#*.}"
case "$x$y$z" in *[!0-9]*) echo "ungueltiger Kern: $core" >&2; exit 1 ;; esac

case "$level" in
  major)   x=$((x + 1)); y=0; z=0; pre="" ;;
  minor)   y=$((y + 1)); z=0; pre="" ;;
  patch)   z=$((z + 1)); pre="" ;;
  release) pre="" ;;
  prerelease)
    if [ -z "$pre" ]; then
      z=$((z + 1)); pre="${tag:-dev}.0"
    elif [ -n "$tag" ] && [ "$pre" != "$tag" ] && [ "${pre#"$tag".}" = "$pre" ]; then
      pre="$tag.0"                       # anderer tag -> ersetzen
    else
      last="${pre##*.}"
      case "$last" in
        ""|*[!0-9]*) pre="$pre.0" ;;     # letzte Kennung nicht numerisch -> .0 anhaengen
        *)           pre="${pre%.*}.$((last + 1))" ;;
      esac
    fi
    ;;
  *) echo "unbekannter level: $level (major|minor|patch|prerelease|release)" >&2; exit 1 ;;
esac

newv="$x.$y.$z"
[ -n "$pre" ] && newv="$newv-$pre"
printf '%s\n' "$newv" > "$file"
echo "$file: $v -> $newv"
