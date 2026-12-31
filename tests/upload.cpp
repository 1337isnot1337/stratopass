#include "transfer_stream.hpp"

#include <iostream>
#include <random>
#include <system_error>
#ifdef _WIN32
#include "windows_host.hpp"
#else
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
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
    check(upload.next().empty(), "upload returned data after EOF");
    check(size != limit || chunks > 1, "full-size upload returned as one chunk");
    check(upload.digest() == digest, "upload digest changed at EOF");
}

void reject(const fs::path& path, size_t cap, const char* message) {
    try {
        sf::Upload upload(path, cap);
    } catch (const std::runtime_error&) {
        return;
    }
    throw std::runtime_error(std::string(message) + " at limit " + std::to_string(cap));
}

#ifndef _WIN32
void check_special_sources(const fs::path& file) {
    // A symlink in a parent component is allowed, but the source itself must be regular.
    const std::string data("a\0b", 3);
    sf::atomic_write(file, data);
    const auto link = file.parent_path() / "link";
    fs::create_directory_symlink(".", link);
    verify(link / file.filename(), data, limit);
    fs::remove(link);
    fs::create_symlink(file.filename(), link);
    reject(link, limit, "followed upload source symlink");
    fs::remove(link);

    // Keep a reader open so a premature read before rejecting the FIFO is observable.
    const auto fifo = file.parent_path() / "fifo";
    check(::mkfifo(fifo.c_str(), 0600) == 0, "create FIFO");
    const int reader = ::open(fifo.c_str(), O_RDONLY | O_NONBLOCK);
    check(reader >= 0, "open FIFO reader");
    const int writer = ::open(fifo.c_str(), O_WRONLY | O_NONBLOCK);
    check(writer >= 0, "open FIFO writer");
    check(::write(writer, "!", 1) == 1, "seed FIFO");
    ::close(writer);
    ::alarm(5); // A blocking open would wait for another writer.
    reject(fifo, limit, "accepted FIFO");
    ::alarm(0);
    char byte;
    check(::read(reader, &byte, 1) == 1 && byte == '!', "upload consumed FIFO data");
    ::close(reader);
    fs::remove(fifo);
}
#endif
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
    reject(dir, limit, "accepted directory");
#ifndef _WIN32
    check_special_sources(file);
#endif
    constexpr size_t sizes[] = {0, 1, 2, 3, 15, 16, 17, 255, 256, 257,
                                16383, 16384, 16385, 65535, 65536, 65537,
                                131071, 131072, 131073, limit};
    std::string data;
    data.reserve(limit);
    for (const auto size : sizes) {
        const auto begin = data.size();
        data.resize(size);
        // Include every byte value and distinguish adjacent blocks.
        for (size_t i = begin; i < size; ++i)
            data[i] = static_cast<char>((i + (i >> 8) + (i >> 16)) & 255);
        sf::atomic_write(file, data);
        // Sizes 0 and 1 cover acceptance and rejection at a zero cap.
        verify(file, data, size);
        if (size) reject(file, size - 1, "accepted oversized upload");
        // Exercise EOF below the cap, including both sides of the 128 KiB boundary.
        if (size < limit) verify(file, data, limit);
    }
    // Windows atomic_write itself rejects files over 16 MiB.
    fs::resize_file(file, limit + 1);
    reject(file, limit, "accepted oversized upload");
    check(fs::remove(file) && fs::is_empty(dir), "upload left temporary files");
    return 0;
} catch (const std::exception& e) {
    std::cerr << "upload test failed: " << e.what() << '\n';
    return 1;
}
