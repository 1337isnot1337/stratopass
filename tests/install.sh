#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
binary=${1:?pass the absolute path to the built stratopass executable}
tmp=$(mktemp -d /tmp/stratopass-install.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
mkdir -p home release tools stage/bin stage/share/bash-completion/completions \
    stage/share/fish/vendor_completions.d stage/share/doc/stratopass
archive=stratopass-linux-x86_64.tar.gz
cp "$binary" stage/bin/stratopass
cp "$repo/completions/stratopass.bash" stage/share/bash-completion/completions/stratopass
cp "$repo/completions/stratopass.fish" stage/share/fish/vendor_completions.d/stratopass.fish
printf '%s\n' 'offline fixture' > stage/share/doc/stratopass/nlohmann-json.copyright
tar -czf "release/$archive" -C stage bin share
if command -v sha256sum >/dev/null; then sha=(sha256sum); else sha=(shasum -a 256); fi
digest=$("${sha[@]}" < "release/$archive")
for target in linux-x86_64 linux-arm64 macos-arm64 macos-x86_64; do
    printf '%s  stratopass-%s.tar.gz\n' "${digest%% *}" "$target"
done > release/SHA256SUMS

cat > tools/uname <<'EOF'
#!/bin/sh
case $1 in
    -s) echo "$KERNEL" ;;
    -m) echo "$MACHINE" ;;
    *) exit 1 ;;
esac
EOF
chmod +x tools/uname
for tool in curl wget gh git ssh; do
    printf '%s\n' '#!/bin/sh' 'touch "$HOME/network-attempt"' 'exit 99' > "tools/$tool"
    chmod +x "tools/$tool"
done
install_local() {
    env -i HOME="$tmp/home" TMPDIR="$tmp" PATH="$tmp/tools:/usr/bin:/bin" \
        KERNEL="${kernel:-Linux}" MACHINE="${machine:-x86_64}" \
        bash "$repo/scripts/install.sh" --from "$tmp/release" "$@"
}
reject() {
    if install_local --prefix "$1" >/dev/null 2>&1; then
        echo "unexpected installation into $1" >&2
        exit 1
    fi
}

for _ in 1 2; do
    install_local
    test -x home/.local/bin/stratopass
    cmp "$binary" home/.local/bin/stratopass
done
install_local --prefix "$tmp/custom prefix"
test -x "custom prefix/bin/stratopass"
cmp "$binary" "custom prefix/bin/stratopass"

# Only the selected archive is available. All fixtures carry the host binary.
check_target() {
    mv "release/$archive" "release/stratopass-$3.tar.gz"
    kernel=$1 machine=$2 install_local --prefix "$tmp/$3"
    cmp "$binary" "$3/bin/stratopass"
    mv "release/stratopass-$3.tar.gz" "release/$archive"
}
check_target Linux aarch64 linux-arm64
check_target Darwin arm64 macos-arm64
check_target Darwin x86_64 macos-x86_64
machine=i686 reject "$tmp/unsupported"

mv release/SHA256SUMS valid
reject "$tmp/missing"
printf '%064d  %s\n' 0 "$archive" > release/SHA256SUMS
reject "$tmp/mismatch"
cat valid valid > release/SHA256SUMS
reject "$tmp/duplicate"
for path in missing/bin/stratopass mismatch/bin/stratopass; do
    [[ ! -e "$path" && ! -L "$path" ]]
done
mv valid release/SHA256SUMS

printf '#!/bin/sh\ntouch "$HOME/ran-existing"\necho "stratopass 0.1.0"\n' > original
mkdir -p existing/bin linked/bin
install -m 755 original existing/bin/stratopass
ln -s "$tmp/existing/bin/stratopass" linked/bin/stratopass
reject "$tmp/linked"
[[ $(readlink linked/bin/stratopass) == "$tmp/existing/bin/stratopass" ]]
reject "$tmp/existing"
[[ -x existing/bin/stratopass && ! -L existing/bin/stratopass ]]
cmp original existing/bin/stratopass

# Simulate the pinned release digest for just the old executable.
cat > tools/sha256sum <<'EOF'
#!/bin/sh
set -e
cat > "$TMPDIR/hash-input"
if cmp -s "$TMPDIR/hash-input" "$TMPDIR/original"; then
    echo '1462c6238339d737ac3e50a1e89379e50156bbc9e1edfcc624a5cdde2635d308  -'
else
    PATH=/usr/bin:/bin
    if command -v sha256sum >/dev/null; then exec sha256sum < "$TMPDIR/hash-input"; fi
    exec shasum -a 256 < "$TMPDIR/hash-input"
fi
EOF
chmod +x tools/sha256sum
reject "$tmp/linked"
install_local --prefix "$tmp/existing"
cmp "$binary" existing/bin/stratopass
test ! -e home/ran-existing
test ! -e home/network-attempt
