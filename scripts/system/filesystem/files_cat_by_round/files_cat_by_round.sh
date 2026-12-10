#!/usr/bin/env bash
set -uo pipefail
export LC_ALL=C
umask 077
usage() { printf 'Usage: %s <folder> <round> [per_round=12]\nPositive decimal counts up to 999999999; exit 0 complete, 1 invalid/incomplete.\n' "$0"; }
if [[ ${1:-} == --help && $# == 1 ]]; then usage; exit 0; fi
if (( $# < 2 || $# > 3 )); then usage >&2; exit 1; fi
for value in "$2" "${3:-12}"; do
    [[ $value =~ ^0*([1-9][0-9]{0,8})$ ]] || { printf 'Error: invalid count: %q\n' "$value" >&2; exit 1; }
done
round_text=$2; per_text=${3:-12}
round=$((10#$round_text)); per_round=$((10#$per_text))
dir=$(realpath -e -- "$1") || exit 1
[[ -d $dir ]] || { printf 'Error: not a directory: %q\n' "$1" >&2; exit 1; }
list=$(mktemp) || exit 1
trap 'rm -f -- "$list"' EXIT
if ! find "$dir" -maxdepth 1 -type f -print0 | sort -z > "$list"; then
    printf 'Error: could not list the folder completely.\n' >&2; exit 1
fi
mapfile -d '' -t files < "$list"
total=${#files[@]}
(( total > 0 )) || { printf 'Error: folder has no regular files.\n' >&2; exit 1; }
last=$(( (total - 1) / per_round + 1 ))
(( round <= last )) || { printf 'Error: round %s exceeds last round %s (%s files).\n' "$round" "$last" "$total" >&2; exit 1; }
start=$(( (round - 1) * per_round )); end=$(( start + per_round ))
(( end <= total )) || end=$total
printf 'Round %s/%s · files %s–%s of %s\n' "$round" "$last" "$((start+1))" "$end" "$total"
failed=0
for ((i=start; i<end; i++)); do
    path=${files[i]}
    printf '\n==============================\nFILE: %q\n==============================\n' "${path##*/}"
    if [[ -L $path || ! -f $path ]] || ! cat -- "$path"; then
        printf 'Error: unable to read regular file: %q (continuing).\n' "$path" >&2; failed=1
    fi
done
exit "$failed"
