#include "transfer_stream.hpp"

#include <cstdlib>
#include <fstream>
#include <iostream>
#include <system_error>
#include <unistd.h>

namespace {
namespace fs = std::filesystem;

void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

struct TempDir {
    char path[64] = "/tmp/stratopass-upload-XXXXXX";
    TempDir() { check(::mkdtemp(path), "mkdtemp"); }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

// Modify the original inode, unlike atomic_write which replaces the directory entry.
void write_byte(const fs::path& path, std::streamoff offset) {
    std::fstream file(path, std::ios::in | std::ios::out | std::ios::binary);
    file.exceptions(std::ios::failbit | std::ios::badbit);
    file.seekp(offset);
    file.put('!');
    file.close();
}
} // namespace

int main() try {
    TempDir temp;
    const auto path = fs::path(temp.path) / "source";
    constexpr size_t max_chunk = 128 * 1024;
    const auto original = std::string(max_chunk, '\0') + std::string(max_chunk + 17, '\xff');
    const auto digest = sf::sha256(original);

    auto exercise = [&](const char* reason, auto mutate, bool after_first = false) {
        sf::atomic_write(path, original);
        sf::Upload upload(path, original.size() + 1);
        check(upload.digest() == digest, "wrong initial upload digest");
        std::string_view remaining(original);
        if (after_first) {
            const auto first = upload.next();
            check(!first.empty() && first.size() <= max_chunk && remaining.starts_with(first),
                  "invalid first upload chunk");
            remaining.remove_prefix(first.size());
        }
        mutate();
        for (;;) {
            std::string_view chunk;
            try {
                chunk = upload.next();
            } catch (const std::runtime_error&) {
                return; // Rejecting the mutation before exposing changed bytes is safe.
            }
            if (chunk.empty()) {
                check(remaining.empty(), "premature verified EOF after mutation");
                return;
            }
            check(remaining.starts_with(chunk), reason);
            remaining.remove_prefix(chunk.size());
        }
    };

    exercise("returned overwritten first byte", [&] { write_byte(path, 0); });
    exercise("returned overwritten final byte", [&] { write_byte(path, original.size() - 1); }, true);
    exercise("returned bytes after truncation", [&] { fs::resize_file(path, 0); }, true);
    exercise("returned appended data", [&] { write_byte(path, original.size()); }, true);
    exercise("followed a replacement path", [&] { sf::atomic_write(path, std::string(original.size(), '!')); });
    return 0;
} catch (const std::exception& e) {
    std::cerr << "upload mutation test failed: " << e.what() << '\n';
    return 1;
}
