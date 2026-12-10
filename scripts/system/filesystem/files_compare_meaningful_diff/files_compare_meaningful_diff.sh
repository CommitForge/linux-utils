#!/usr/bin/env bash
# GNU diff owns tree traversal, filename quoting and the 0/1/2 exit contract.
set -u
export LC_ALL=C
if [[ ${1:-} == --help && $# == 1 ]]; then
    printf 'Usage: %s <folder_a> <folder_b>\nExit: 0 identical, 1 different, 2 error/incomplete. Symlinks compare by target.\n' "$0"
    exit 0
fi
if [[ $# != 2 || ! -d $1 || ! -d $2 ]]; then
    printf 'Usage: %s <folder_a> <folder_b> (both must be directories)\n' "$0" >&2
    exit 2
fi
exec diff --brief --recursive --no-dereference -- "$1" "$2"
