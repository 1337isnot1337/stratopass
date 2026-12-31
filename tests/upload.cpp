#include "transfer_stream.hpp"

#include <iostream>
#include <random>
#include <system_error>
#ifdef _WIN32
#include "windows_host.hpp"
#else
#include <sys/stat.h>
#endif

namespace {
namespace fs = std::filesystem;
constexpr size_t limit = 16 * 1024 * 1024;

void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

struct TempDir {
    fs::path path = fs::temp_directory_path() / ("sf-upload-" + std::to_string(std::random_device{}()));
    TempDir() {
#ifdef _WIN32
        check(fs::create_directory(path), "create temporary directory");
#else
        check(::mkdir(path.c_str(), 0700) == 0, "create private temporary directory");
#endif
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void verify(const fs::path& path, std::string_view expected, size_t cap) {
    const auto digest = sf::sha256(expected);
    sf::Upload upload(path, cap);
    check(upload.digest() == digest, "wrong digest before upload");
    size_t chunks = 0;
    const auto size = expected.size();
    for (;;) {
        const auto chunk = upload.next();
        if (chunk.empty()) break;
        check(chunk == expected.substr(0, chunk.size()), "incorrect upload bytes");
        expected.remove_prefix(chunk.size());
        ++chunks;
    }
    check(expected.empty(), "premature upload EOF");
    check(size != limit || chunks > 1, "full-size upload returned as one chunk");
    check(upload.digest() == digest, "upload digest changed at EOF");
}

void reject_oversize(const fs::path& path, size_t cap) {
    try {
        sf::Upload upload(path, cap);
    } catch (const std::exception&) {
        return;
    }
    throw std::runtime_error("accepted oversized upload at limit " + std::to_string(cap));
}
} // namespace

int main() try {
    TempDir temp;
    auto dir = temp.path;
#ifdef _WIN32
    // Exclusively own the outer directory before creating the user-only DACL.
    dir /= "private";
    sf::private_dir(dir, true);
#endif
    const auto file = dir / u8"binary \u96ea.dat";
    constexpr size_t sizes[] = {0, 1, 16383, 16384, 16385, 65535, 65536, 65537,
                                131071, 131072, 131073, limit, limit + 1};
    std::string data;
    data.reserve(limit + 1);
    for (const auto size : sizes) {
        const auto begin = data.size();
        data.resize(size);
        // Include every byte value and distinguish adjacent blocks.
        for (size_t i = begin; i < size; ++i)
            data[i] = static_cast<char>((i + (i >> 8) + (i >> 16)) & 255);
        sf::atomic_write(file, data);
        if (size <= limit) verify(file, data, size);
        if (size == 65537) verify(file, data, limit);
        if (size) reject_oversize(file, size - 1);
    }
    check(fs::remove(file) && fs::is_empty(dir), "upload left temporary files");
    return 0;
} catch (const std::exception& e) {
    std::cerr << "upload test failed: " << e.what() << '\n';
    return 1;
}
