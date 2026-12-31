#!/usr/bin/env bash
# Install only the pinned StratoPass executable. No sudo or shell startup edits.
set -euo pipefail
umask 077
unset TAR_OPTIONS GZIP

version=0.1.0
archive=stratopass-linux-x86_64.tar.gz
base=https://github.com/1337isnot1337/stratopass/releases/download/v$version
prefix=
from=

fail() { printf 'StratoPass install failed. %s\n' "$*" >&2; exit 1; }
while (( $# )); do
    case $1 in
        -h|--help)
            printf 'Usage: bash scripts/install.sh [--prefix DIR] [--from DIR]\n'
            exit 0 ;;
        --prefix|--from)
            [[ -n ${2:-} && $2 != --* ]] || fail "$1 needs a directory"
            if [[ $1 == --prefix ]]; then prefix=$2; else from=$2; fi
            shift 2 ;;
        *) fail "Unknown option $1" ;;
    esac
done

[[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail "Linux x86_64 is required"
[[ -n $prefix ]] || prefix=${HOME:?Set HOME or use --prefix}/.local
[[ $prefix == /* ]] || prefix=$PWD/$prefix
bin=${prefix%/}/bin
dest=$bin/stratopass
[[ ! -L $prefix && ! -L $bin && ! -L $dest ]] || fail "Refusing a symlink at $prefix, $bin or $dest"
[[ ! -e $dest || ( -f $dest && -x $dest ) ]] || fail "Refusing to replace $dest"
mkdir -p -- "$bin"
stage=$(mktemp -d -- "$bin/.stratopass.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 1' HUP INT TERM

for file in SHA256SUMS "$archive"; do
    if [[ -n $from ]]; then
        [[ -f $from/$file ]] || fail "Missing $from/$file"
        cp -- "$from/$file" "$stage/$file"
    else
        curl -q -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 15 \
            --max-time 180 --retry 2 -o "$stage/$file" "$base/$file"
    fi
done

# Accept one GNU sha256sum record for this exact archive. Never open paths
# supplied by the checksum file.
record='^([[:xdigit:]]{64}) [ *](.+)$'
expected=
while IFS= read -r line || [[ -n $line ]]; do
    if [[ $line =~ $record && ${BASH_REMATCH[2]} == "$archive" ]]; then
        [[ -z $expected ]] || fail "Duplicate checksum for $archive"
        expected=${BASH_REMATCH[1],,}
    fi
done < "$stage/SHA256SUMS"
[[ -n $expected ]] || fail "Missing checksum for $archive"
actual=$(sha256sum < "$stage/$archive")
[[ ${actual%% *} == "$expected" ]] || fail "SHA-256 mismatch for $archive"

# Stream a single member to a file we name. Never unpack archive paths.
member=bin/stratopass
[[ $(tar -tzf "$stage/$archive" -- "$member") == "$member" ]] || fail "Expected one $member"
exe=$stage/stratopass
tar -xOzf "$stage/$archive" -- "$member" > "$exe"
chmod 755 "$exe"
reported=$("$exe" --version </dev/null) || fail "Cannot run the staged executable"
[[ $reported == "stratopass $version" ]] || fail "Expected stratopass $version"

# A hard link publishes the verified file atomically and cannot replace a
# concurrently created destination. Never run an existing binary to identify it.
if [[ -e $dest || -L $dest ]]; then
    [[ ! -L $dest && -f $dest && -x $dest ]] && cmp -s -- "$exe" "$dest" ||
        fail "Refusing to replace $dest"
else
    ln -T -- "$exe" "$dest" || fail "Cannot install $dest"
fi
printf 'Installed %s at %s\n' "$reported" "$dest"
if [[ :${PATH:-}: != *":$bin:"* ]]; then
    printf 'Add %s to your PATH to run stratopass by name.\n' "$bin"
fi
