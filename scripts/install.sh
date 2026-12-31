#!/usr/bin/env bash
# Install only the pinned StratoPass executable. No sudo or shell startup edits.
set -euo pipefail
umask 077
unset TAR_OPTIONS GZIP

version=0.3.0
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
target=stratopass-$os-$arch
archive=$target.tar.gz
if command -v sha256sum >/dev/null; then sha=(sha256sum); else sha=(shasum -a 256); fi

# Older installers left no receipt. These are hashes of bin/stratopass
# extracted from the verified v0.1.0 and v0.2.0 archives, in that order.
legacy_release() {
    case $os-$arch:$1 in
        linux-x86_64:1462c6238339d737ac3e50a1e89379e50156bbc9e1edfcc624a5cdde2635d308) return 0 ;;
        linux-x86_64:bb5ca7ff7a94b51aa81427cb3a8633f1f8cf09ee3f5a2e07072a94abe1811337) return 0 ;;
        linux-arm64:e11679bd6bf74c62e998ee172c86cf5bc43c75c02240b49c471e949b3e4020cc) return 0 ;;
        macos-x86_64:d67aceee9048b6e610ff8548cb706ed037cad38cd356574a7c6094cc2f7a0f9e) return 0 ;;
        macos-arm64:4bf6a23ac6faef0d987322d043b455a522aa4125821dd7ebda09912b0027c07b) return 0 ;;
        *) return 1 ;;
    esac
}

[[ -n $prefix ]] || prefix=${HOME:?Set HOME or use --prefix}/.local
[[ $prefix == /* ]] || prefix=$PWD/$prefix
while [[ $prefix != / && $prefix == */ ]]; do prefix=${prefix%/}; done
[[ -z $from || $from == /* ]] || from=$PWD/$from
bin=${prefix%/}/bin
dest=$bin/stratopass
stamp=$bin/.stratopass.sha256
[[ ! -L $prefix && ! -L $bin && ! -L $dest ]] || fail "Refusing a symlink at $prefix, $bin or $dest"
[[ ! -e $dest || ( -f $dest && -x $dest ) ]] || fail "Refusing to replace $dest"
mkdir -p "$bin"
stage=$(mktemp -d "$bin/.stratopass.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM

# Check the local receipt before fetching anything. Pin the file and accept
# exactly one private, user-owned record for this target. Never open a path
# supplied by the receipt.
saved=
if [[ -e $stamp || -L $stamp ]]; then
    [[ ! -L $stamp && -f $stamp ]] || fail "Refusing unsafe $stamp"
    ln "$stamp" "$stage/old-stamp"
    mode=$(stat -c %a "$stage/old-stamp" 2>/dev/null || stat -f %Lp "$stage/old-stamp")
    [[ ! -L $stage/old-stamp && -O $stage/old-stamp && $mode == 600 ]] || fail "Refusing unsafe $stamp"
    IFS= read -r -n 64 saved < "$stage/old-stamp" || fail "Invalid $stamp"
    printf '%s  %s\n' "$saved" "$target" > "$stage/check"
    [[ $saved =~ ^[0-9a-f]{64}$ ]] && cmp -s "$stage/check" "$stage/old-stamp" || fail "Invalid $stamp"
fi

fetch() {
    local file=$1
    if [[ -n $from ]]; then
        [[ -f $from/$file ]] || fail "Missing $from/$file"
        cp "$from/$file" "$stage/$file"
    else
        curl -q -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 15 \
            --max-time 180 --retry 2 -o "$stage/$file" "$base/$file"
    fi
}

# Accept one GNU sha256sum record for this exact archive. Never open paths
# supplied by the checksum file.
fetch SHA256SUMS
record='^([[:xdigit:]]{64}) [ *](.+)$'
expected=
while IFS= read -r line || [[ -n $line ]]; do
    line=${line%$'\r'}
    if [[ $line =~ $record && ${BASH_REMATCH[2]} == "$archive" ]]; then
        [[ -z $expected ]] || fail "Duplicate checksum for $archive"
        expected=${BASH_REMATCH[1]}
    fi
done < "$stage/SHA256SUMS"
[[ -n $expected ]] || fail "Missing checksum for $archive"
fetch "$archive"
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

# The archive checksum and the installed executable checksum cover different
# bytes. Reuse the latter for future upgrades, never to bypass verification.
fresh=$("${sha[@]}" < "$exe")
fresh=${fresh%% *}
if [[ -n $saved ]]; then
    [[ ! -L $stamp && $stamp -ef $stage/old-stamp ]] || fail "Changed during install: $stamp"
else
    [[ ! -L $stamp && ! -e $stamp ]] || fail "Changed during install: $stamp"
fi
if [[ $fresh != "$saved" ]]; then
    printf '%s  %s\n' "$fresh" "$target" > "$stage/.stratopass.sha256"
    chmod 600 "$stage/.stratopass.sha256"
fi

# Link into the directory without clobbering a concurrent fresh install.
if [[ ! -e $dest && ! -L $dest ]]; then
    ln "$exe" "$bin/" || fail "Cannot install $dest"
elif [[ -L $dest || ! -f $dest || ! -x $dest ]]; then
    fail "Refusing to replace $dest"
elif ! cmp -s "$exe" "$dest"; then
    # Pin the inode while checking the old executable. Never run it.
    ln "$dest" "$stage/previous"
    actual=$("${sha[@]}" < "$stage/previous")
    actual=${actual%% *}
    legacy_release "$actual" || [[ -n $saved && $saved == "$actual" ]] || fail "Refusing to replace $dest"
    [[ ! -L $dest && $dest -ef $stage/previous ]] || fail "Changed during install: $dest"
    mv -f "$exe" "$bin/"
fi
if [[ -z $saved ]]; then
    ln "$stage/.stratopass.sha256" "$bin/" || fail "Cannot record $stamp"
elif [[ $saved != "$fresh" ]]; then
    [[ ! -L $stamp && $stamp -ef $stage/old-stamp ]] || fail "Changed during install: $stamp"
    mv -f "$stage/.stratopass.sha256" "$bin/"
fi
printf 'Installed %s at %s\n' "$reported" "$dest"
if [[ :${PATH:-}: != *":$bin:"* ]]; then
    printf 'Add %s to your PATH to run stratopass by name.\n' "$bin"
fi
