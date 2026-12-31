#!/usr/bin/env bash
# Install only the pinned StratoPass executable. No sudo or shell startup edits.
set -euo pipefail
umask 077
unset TAR_OPTIONS GZIP

version=0.2.0
previous=1462c6238339d737ac3e50a1e89379e50156bbc9e1edfcc624a5cdde2635d308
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

case $(uname -s) in
    Linux) os=linux ;;
    Darwin) os=macos ;;
    *) fail "Linux or macOS is required" ;;
esac
case $(uname -m) in
    x86_64) arch=x86_64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) fail "x86_64 or ARM64 is required" ;;
esac
archive=stratopass-$os-$arch.tar.gz
if command -v sha256sum >/dev/null; then sha=(sha256sum); else sha=(shasum -a 256); fi

[[ -n $prefix ]] || prefix=${HOME:?Set HOME or use --prefix}/.local
[[ $prefix == /* ]] || prefix=$PWD/$prefix
while [[ $prefix != / && $prefix == */ ]]; do prefix=${prefix%/}; done
[[ -z $from || $from == /* ]] || from=$PWD/$from
bin=${prefix%/}/bin
dest=$bin/stratopass
[[ ! -L $prefix && ! -L $bin && ! -L $dest ]] || fail "Refusing a symlink at $prefix, $bin or $dest"
[[ ! -e $dest || ( -f $dest && -x $dest ) ]] || fail "Refusing to replace $dest"
mkdir -p "$bin"
stage=$(mktemp -d "$bin/.stratopass.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM

for file in SHA256SUMS "$archive"; do
    if [[ -n $from ]]; then
        [[ -f $from/$file ]] || fail "Missing $from/$file"
        cp "$from/$file" "$stage/$file"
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
        expected=${BASH_REMATCH[1]}
    fi
done < "$stage/SHA256SUMS"
[[ -n $expected ]] || fail "Missing checksum for $archive"
actual=$("${sha[@]}" < "$stage/$archive")
(shopt -s nocasematch; [[ ${actual%% *} == "$expected" ]]) || fail "SHA-256 mismatch for $archive"

# Stream a single member to a file we name. Never unpack archive paths.
member=bin/stratopass
[[ $(tar -tzf "$stage/$archive" "$member") == "$member" ]] || fail "Expected one $member"
exe=$stage/stratopass
tar -xOzf "$stage/$archive" "$member" > "$exe"
chmod 755 "$exe"
reported=$("$exe" --version </dev/null) || fail "Cannot run the staged executable"
[[ $reported == "stratopass $version" ]] || fail "Expected stratopass $version"

# Link into the directory without clobbering a concurrent fresh install.
if [[ ! -e $dest && ! -L $dest ]]; then
    ln "$exe" "$bin/" || fail "Cannot install $dest"
elif [[ -L $dest || ! -f $dest || ! -x $dest ]]; then
    fail "Refusing to replace $dest"
elif ! cmp -s "$exe" "$dest"; then
    # Pin the inode while checking the official 0.1.0 executable. Never run it.
    ln "$dest" "$stage/previous"
    actual=$("${sha[@]}" < "$stage/previous")
    [[ ${actual%% *} == "$previous" && ! -L $dest && $dest -ef $stage/previous ]] ||
        fail "Refusing to replace $dest"
    mv -f "$exe" "$bin/"
fi
printf 'Installed %s at %s\n' "$reported" "$dest"
if [[ :${PATH:-}: != *":$bin:"* ]]; then
    printf 'Add %s to your PATH to run stratopass by name.\n' "$bin"
fi
