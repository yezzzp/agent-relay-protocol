#!/usr/bin/env bash
#
# tests/preview.sh — preview groups (several sessions, one port) and group integration.
# Throwaway repos in a temp dir, temp HOME, temp AGENT_CORE_DB.

set -u

REPO="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
ARP="$REPO/bin/arp"

WORK="$(mktemp -d)"
DUR=$((3000 + RANDOM % 900)); MARK="vite $DUR"   # built at run time: pgrep never matches the launching shell
trap 'pkill -f "$MARK" 2>/dev/null; rm -rf "$WORK"' EXIT
export HOME="$WORK/home"; mkdir -p "$HOME"
export AGENT_CORE_DB="$WORK/tests.db"
export AGENT_CORE_CONFIG_HOME="$WORK/cfg"
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t

if [ -t 1 ]; then G=$'\033[32m'; R=$'\033[31m'; B=$'\033[1m'; O=$'\033[0m'; else G=""; R=""; B=""; O=""; fi
pass=0; fail=0
ok() { printf '  %s✓%s %s\n' "$G" "$O" "$1"; pass=$((pass + 1)); }
ko() { printf '  %s✗%s %s\n      %s\n' "$R" "$O" "$1" "$2"; fail=$((fail + 1)); }
eq() { [ "$2" = "$3" ] && ok "$1" || ko "$1" "expected «$3», got «$2»"; }
has() { case "$2" in *"$3"*) ok "$1" ;; *) ko "$1" "missing «$3» in «$2»" ;; esac; }
group() { printf '\n%s%s%s\n' "$B" "$1" "$O"; }

# newrepo <name> -> main checkout. verify.full counts its runs in $WORK/<name>.runs.
newrepo() {
  local d="$WORK/$1"
  git init -q "$d" && git -C "$d" symbolic-ref HEAD refs/heads/main
  mkdir -p "$d/.arp" "$d/migrations"
  cat > "$d/.arp/config.toml" <<CFG
[verify]
quick = "true"
full = "echo run >> $WORK/$1.runs"
e2e = ""
e2e_full = ""
[env]
web_port = 39111
api_port = 39112
[preview]
start = "bash -c 'exec -a vite sleep $DUR'"
exclusive = ["migrations/"]
CFG
  echo base > "$d/a.txt"
  git -C "$d" add -A && git -C "$d" commit -qm base
  git -C "$d" branch develop
  git -C "$d" worktree add -q "$d-wt/develop" develop
  printf '%s' "$d"
}
feature() {
  local wt="$1-wt/$2"
  git -C "$1" worktree add -q -b "$2" "$wt" develop
  mkdir -p "$(dirname "$wt/$3")"
  echo "$4" > "$wt/$3"
  git -C "$wt" add -A && git -C "$wt" commit -qm "feat: $2"
}

group "two sessions, one port"
r="$(newrepo two)"
feature "$r" login login.txt "login"
feature "$r" lira lira.txt "lira"
out="$(cd "$r-wt/login" && "$ARP" preview join 2>&1)"; rc=$?
eq "the first session makes the group" "$rc" "0"
has "it names the port" "$out" "web 39111"
out="$(cd "$r-wt/lira" && "$ARP" preview join 2>&1)"; rc=$?
eq "the second joins it" "$rc" "0"
has "same port" "$out" "web 39111"
has "it says with whom" "$out" "login"
p="$r-wt/preview-main"
[ -f "$p/login.txt" ] && [ -f "$p/lira.txt" ] && ok "the preview holds both branches" || ko "the preview holds both branches" "$(ls "$p")"
sleep 0.5
eq "one server for the group" "$(pgrep -fc "$MARK")" "1"
echo more > "$r-wt/lira/lira2.txt"; git -C "$r-wt/lira" add -A; git -C "$r-wt/lira" commit -qm more
( cd "$r-wt/lira" && "$ARP" verify ) >/dev/null 2>&1
[ -f "$p/lira2.txt" ] && ok "a passing verify refreshes the preview" || ko "a passing verify refreshes the preview" "lira2.txt missing"

group "the group integrates together, in one verify"
out="$(cd "$r-wt/login" && "$ARP" integrate login 2>&1)"; rc=$?
eq "a ready member is held, not refused" "$rc" "0"
has "it says who it waits for" "$out" "lira"
eq "develop did not move" "$(git -C "$r" rev-parse develop)" "$(git -C "$r" rev-parse main)"
out="$(cd "$r-wt/lira" && "$ARP" integrate lira 2>&1)"; rc=$?
eq "the last one lands the group" "$rc" "0"
git -C "$r" merge-base --is-ancestor login develop && git -C "$r" merge-base --is-ancestor lira develop \
  && ok "both branches are in develop" || ko "both branches are in develop" "missing"
eq "one full verify for two branches" "$(wc -l < "$WORK/two.runs" | tr -d ' ')" "1"
[ -d "$p" ] && ko "the group dissolves after landing" "preview worktree still there" || ok "the group dissolves after landing"
sleep 0.5
eq "its server is stopped" "$(pgrep -fc "$MARK")" "0"

group "a clash goes to another group"
r="$(newrepo clash)"
feature "$r" one same.txt "one"
feature "$r" two same.txt "two"
( cd "$r-wt/one" && "$ARP" preview join ) >/dev/null 2>&1
out="$(cd "$r-wt/two" && "$ARP" preview join 2>&1)"; rc=$?
eq "a branch that clashes is refused" "$rc" "1"
has "it names the file" "$out" "same.txt"
[ "$(cat "$r-wt/preview-main/same.txt")" = "one" ] && ok "the preview keeps the first one intact" || ko "the preview keeps the first one intact" "changed"
out="$(cd "$r-wt/two" && "$ARP" preview join big 2>&1)"; rc=$?
eq "it can open its own group" "$rc" "0"
has "on the next port" "$out" "web 39112"
out="$(cd "$r" && "$ARP" preview status 2>&1)"
has "status lists both groups" "$out" "big:"

group "two migrations cannot share a database"
r="$(newrepo mig)"
feature "$r" m1 migrations/001.txt "1"
feature "$r" m2 migrations/002.txt "2"
( cd "$r-wt/m1" && "$ARP" preview join ) >/dev/null 2>&1
out="$(cd "$r-wt/m2" && "$ARP" preview join 2>&1)"; rc=$?
eq "a second migration is refused" "$rc" "1"
has "it says why" "$out" "migrations/001.txt"

group "--now lands one alone"
r="$(newrepo now)"
feature "$r" fast f.txt "f"
feature "$r" slow s.txt "s"
( cd "$r-wt/fast" && "$ARP" preview join ) >/dev/null 2>&1
( cd "$r-wt/slow" && "$ARP" preview join ) >/dev/null 2>&1
out="$(cd "$r-wt/fast" && "$ARP" integrate --now fast 2>&1)"; rc=$?
eq "--now lands it" "$rc" "0"
git -C "$r" merge-base --is-ancestor slow develop && ko "the other stays out" "slow landed" || ok "the other stays out"
out="$(cd "$r" && "$ARP" preview status 2>&1)"
has "the group keeps the other" "$out" "slow"
case "$out" in *fast*) ko "and drops the landed one" "$out" ;; *) ok "and drops the landed one" ;; esac

group "leave"
out="$(cd "$r-wt/slow" && "$ARP" preview leave 2>&1)"
has "the last to leave removes the group" "$out" "removed"
[ -d "$r-wt/preview-main" ] && ko "no preview worktree left" "still there" || ok "no preview worktree left"

group "sessions that step on each other are told"
r="$(newrepo lap)"
feature "$r" menu-a menu.txt "a"
feature "$r" menu-b other.txt "b"
echo "b" > "$r-wt/menu-b/menu.txt"
out="$(cd "$r" && AGENT_CORE_CONFIG_HOME="$WORK/cfg-on" "$ARP" sessions 2>&1)"
has "the board shows the overlap, uncommitted changes included" "$out" "overlap: menu-a and menu-b both change menu.txt"
( cd "$r" && "$ARP" adopt ) >/dev/null 2>&1
out="$(cd "$r-wt/menu-b" && python3 -I "$REPO/lib/run.py" session-start --cwd "$r-wt/menu-b" 2>&1 </dev/null)"
has "session start tells the session" "$out" "Other sessions touch your files"
has "and names the other one" "$out" "- menu-a: menu.txt"

printf '\n%s%d passed, %d failed%s\n' "$B" "$pass" "$fail" "$O"
[ "$fail" -eq 0 ]
