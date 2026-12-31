#!/usr/bin/env bash
set -euo pipefail
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
binary=${1:?pass the absolute path to the built stratopass executable}
tmp=$(mktemp -d /tmp/stratopass-install.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir home release tools
archive=stratopass-linux-x86_64.tar.gz
install -Dm755 "$binary" stage/bin/stratopass
install -Dm644 "$repo/completions/stratopass.bash" stage/share/bash-completion/completions/stratopass
install -Dm644 "$repo/completions/stratopass.fish" stage/share/fish/vendor_completions.d/stratopass.fish
mkdir -p stage/share/doc/stratopass
printf '%s\n' 'offline fixture' > stage/share/doc/stratopass/nlohmann-json.copyright
tar -czf "release/$archive" -C stage bin share
(cd release && sha256sum "$archive" > SHA256SUMS)

for tool in curl wget gh git ssh; do
    printf '%s\n' '#!/bin/sh' 'touch "$HOME/network-attempt"' 'exit 99' > "tools/$tool"
    chmod +x "tools/$tool"
done
install_local() {
    env -i HOME="$tmp/home" TMPDIR="$tmp" PATH="$tmp/tools:/usr/bin:/bin" \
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

mv release/SHA256SUMS valid
reject "$tmp/missing"
printf '%064d  %s\n' 0 "$archive" > release/SHA256SUMS
reject "$tmp/mismatch"
for path in missing/bin/stratopass mismatch/bin/stratopass; do
    [[ ! -e "$path" && ! -L "$path" ]]
done
mv valid release/SHA256SUMS

printf '#!/bin/sh\nexit 91\n' > original
install -Dm755 original existing/bin/stratopass
mkdir -p linked/bin
ln -s "$tmp/existing/bin/stratopass" linked/bin/stratopass
reject "$tmp/linked"
[[ $(readlink linked/bin/stratopass) == "$tmp/existing/bin/stratopass" ]]
reject "$tmp/existing"
[[ -x existing/bin/stratopass && ! -L existing/bin/stratopass ]]
cmp original existing/bin/stratopass
test ! -e home/network-attempt
