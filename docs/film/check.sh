#!/bin/sh
set -eu
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
c++ -std=c++20 -x c++ -o "$work/check" - <<'CPP'
#include <charconv>
#include <cstdio>
int main() {
    char text[16];
    for (int i=0; i<4096; ++i) {
        auto [end, ec] = std::to_chars(text, text+sizeof text, i, 16);
        int value = -1;
        auto [pos, error] = std::from_chars(text, end, value, 16);
        if (ec != std::errc{} || error != std::errc{} || pos != end || value != i)
            return 1;
    }
    std::puts("4,096 checks passed");
}
CPP
"$work/check"
