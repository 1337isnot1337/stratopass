#include "transfer_stream.hpp"

#include <cstddef>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>

namespace {
void expect_closed(auto operation, const char* message) {
    try {
        operation();
    } catch (const std::logic_error&) {
        return;
    }
    throw std::runtime_error(message);
}
} // namespace

int main() try {
    sf::StreamDigest empty;
    if (empty.finish() != sf::sha256("")) throw std::runtime_error("incorrect empty digest");
    expect_closed([&] { empty.finish(); }, "accepted a second finish");

    // Include every byte value, distinct 64 KiB blocks and a short final fragment.
    std::string data(128 * 1024 + 17, '\0');
    for (std::size_t i = 0; i < data.size(); ++i)
        data[i] = static_cast<char>((i + i / 65536) & 0xff);
    const std::string_view bytes(data);
    const auto expected = sf::sha256(bytes);

    // A snapshot must preserve even a partial block for subsequent updates.
    sf::StreamDigest prefix;
    prefix.update(bytes.substr(0, 65537));
    const auto first = sf::sha256(bytes.substr(0, 65537));
    if (prefix.snapshot() != first || prefix.snapshot() != first)
        throw std::runtime_error("incorrect repeated prefix digest");
    prefix.update(bytes.substr(65537));
    if (prefix.snapshot() != expected || prefix.finish() != expected)
        throw std::runtime_error("snapshot changed the running digest");
    expect_closed([&] { prefix.snapshot(); }, "accepted a snapshot after finish");

    // Keep a second context open while finishing the fragmented streams.
    sf::StreamDigest whole;
    whole.update(bytes);
    for (std::size_t chunk : {1, 63, 64, 65, 65536}) {
        sf::StreamDigest digest;
        for (std::size_t offset = 0; offset < bytes.size(); offset += chunk)
            digest.update(bytes.substr(offset, chunk));
        digest.update({});
        if (digest.finish() != expected)
            throw std::runtime_error("incorrect digest for chunk size " + std::to_string(chunk));
    }
    if (whole.finish() != expected) throw std::runtime_error("incorrect single-update digest");
    expect_closed([&] { whole.update("extra"); }, "accepted an update after finish");
    expect_closed([&] { whole.update({}); }, "accepted an empty update after finish");
    return 0;
} catch (const std::exception& e) {
    std::cerr << "stream digest test failed: " << e.what() << '\n';
    return 1;
}
