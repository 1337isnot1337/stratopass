#include "sf.hpp"

#include <algorithm>
#include <cerrno>
#include <charconv>
#include <cstdio>
#include <fcntl.h>
#ifdef __APPLE__
#include <cstdlib>
#else
#include <sys/random.h>
#endif
#include <sys/stat.h>
#include <system_error>
#include <unistd.h>
#include <utility>

namespace sf {
namespace {
struct Fd {
    int value;
    explicit Fd(int fd) : value(fd) {}
    Fd(const Fd&) = delete;
    Fd& operator=(const Fd&) = delete;
    ~Fd() { if (value >= 0) ::close(value); }
};

[[noreturn]] void fail(const char* operation, const fs::path& p, int error) {
    throw fs::filesystem_error(operation, p, std::error_code(error, std::generic_category()));
}

void check_path(const fs::path& p) {
    if (p.native().find('\0') != std::string::npos) fail("invalid path", p, EINVAL);
}

#if defined(O_PATH)
constexpr int access_mode = O_PATH;
#elif defined(O_SEARCH)
constexpr int access_mode = O_SEARCH;
#else
constexpr int access_mode = O_RDONLY;
#endif

std::string read_at(int dir, const fs::path& p, size_t limit, std::string result) {
    check_path(p);
    // Reject a final symlink at open time and avoid blocking on a FIFO before fstat.
    Fd file(::openat(dir, p.c_str(), O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOCTTY | O_NOFOLLOW));
    if (file.value < 0) fail("open", p, errno);
    struct stat info{};
    if (::fstat(file.value, &info) < 0) fail("fstat", p, errno);
    if (!S_ISREG(info.st_mode)) fail("not a regular file", p, EINVAL);

    // Only file bytes count toward the limit. Also bound the sum before reserving.
    size_t left = std::min(limit, result.max_size() - result.size());
    char buffer[16384];
    if (info.st_size > 0) {
        const auto size = static_cast<std::uintmax_t>(info.st_size);
        if (size > left) fail("read limit exceeded", p, EFBIG);
        if (size > sizeof buffer) result.reserve(result.size() + static_cast<size_t>(size));
    }
    for (;;) {
        // Probe for EOF even at the limit. Files can grow or report size zero.
        const size_t request = left < sizeof buffer ? left + 1 : sizeof buffer;
        const ssize_t n = ::read(file.value, buffer, request);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) fail("read", p, errno);
        if (n == 0) return result;
        const auto count = static_cast<size_t>(n);
        if (count > left) fail("read limit exceeded", p, EFBIG);
        result.append(buffer, count);
        left -= count;
    }
}

} // namespace

std::string read_file(const fs::path& p, size_t limit, std::string result) {
    return read_at(AT_FDCWD, p, limit, std::move(result));
}

std::string read_relative_file(const fs::path& p, size_t limit) {
    check_path(p);
    if (p.has_root_path() || p.filename().empty()) fail("invalid relative file", p, EINVAL);
    // Pin each parent as we descend so a replaced symlink cannot redirect an upload.
    Fd parent(-1);
    for (const auto& part : p.parent_path()) {
        if (part == "..") fail("invalid parent", p, EINVAL);
        Fd next(::openat(parent.value < 0 ? AT_FDCWD : parent.value, part.c_str(),
                         access_mode | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC));
        if (next.value < 0) fail("open directory", p, errno);
        std::swap(parent.value, next.value);
    }
    return read_at(parent.value < 0 ? AT_FDCWD : parent.value, p.filename(), limit, {});
}

void atomic_write(const fs::path& p, const std::string& data) {
    check_path(p);
    const auto name = p.filename();
    if (name.empty()) fail("missing filename", p, EINVAL);
    const auto parent = p.has_parent_path() ? p.parent_path() : fs::path(".");
    // Pin the directory across creation, cleanup and replacement. Callers must
    // prevent untrusted writers from replacing our temporary entry before rename.
    Fd dir(::open(parent.c_str(), access_mode | O_DIRECTORY | O_CLOEXEC));
    if (dir.value < 0) fail("open directory", parent, errno);

    // One entropy request and a stack buffer for the prefix, 16 hex digits and NUL.
    std::uint64_t nonce;
    char temp[sizeof(".sf-") + 2 * sizeof(nonce)] = ".sf-";
    Fd file(-1);
    for (int attempt = 0; attempt < 128; ++attempt) {
#ifdef __APPLE__
        ::arc4random_buf(&nonce, sizeof(nonce));
#else
        if (::getentropy(&nonce, sizeof(nonce)) != 0) fail("generate temporary name", p, errno);
#endif
        const auto suffix = std::to_chars(temp + 4, temp + sizeof(temp) - 1, nonce, 16);
        *suffix.ptr = '\0';
        if (temp == name.native()) continue;
        file.value = ::openat(dir.value, temp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
        if (file.value >= 0) break;
        if (errno != EEXIST) fail("create temporary file", p, errno);
    }
    if (file.value < 0) fail("create temporary file", p, EEXIST);

    try {
        if (::fchmod(file.value, 0600) < 0) fail("set file permissions", p, errno);
        for (size_t offset = 0; offset < data.size();) {
            const auto count = std::min<size_t>(data.size() - offset, 1024 * 1024);
            const ssize_t n = ::write(file.value, data.data() + offset, count);
            if (n < 0 && errno == EINTR) continue;
            if (n < 0) fail("write", p, errno);
            if (n == 0) fail("short write", p, EIO);
            offset += static_cast<size_t>(n);
        }
        while (::fsync(file.value) < 0) {
            if (errno != EINTR) fail("fsync", p, errno);
        }
        if (::close(std::exchange(file.value, -1)) < 0) fail("close", p, errno);
        if (::renameat(dir.value, temp, dir.value, name.c_str()) < 0)
            fail("rename", p, errno);
    } catch (...) {
        ::unlinkat(dir.value, temp, 0);
        throw;
    }
}
} // namespace sf
