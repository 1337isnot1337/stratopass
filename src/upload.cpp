#include "transfer_stream.hpp"

#include <algorithm>
#include <optional>
#include <utility>
#ifdef _WIN32
#include "windows_host.hpp"
#include <system_error>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace sf {
struct Upload::Impl {
    char buffer[128 * 1024];
    std::vector<std::string> prefixes;
    std::optional<StreamDigest> recheck;
    std::string digest;
    size_t remaining = 0, index = 0;
    bool failed = false;

    // Check the open file, even if the name has since been replaced.
    struct Stamp {
        std::uintmax_t size;
        std::uint64_t modified;
        bool operator==(const Stamp&) const = default;
    } original{};

#ifdef _WIN32
    windows_host::Handle file;

    void open_source(const fs::path& path) {
        const auto name = path.filename();
        if (path.native().find(L'\0') != std::wstring::npos || name.empty() || name == L"." ||
            name == L".." || name.native().find(L':') != std::wstring::npos)
            throw std::runtime_error("invalid upload source");
        std::error_code error;
        auto full = fs::absolute(path, error);
        if (error || full.native().size() > 32767) throw std::runtime_error("invalid upload source");
        full.make_preferred();
        file.handle = ::CreateFileW(full.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                                    nullptr, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (file.handle == INVALID_HANDLE_VALUE) throw std::runtime_error("cannot open upload source");
    }

    Stamp stamp() const {
        const auto info = windows_host::inspect_handle(file.handle);
        const auto& time = info.ftLastWriteTime;
        return {(std::uint64_t(info.nFileSizeHigh) << 32) | info.nFileSizeLow,
                (std::uint64_t(time.dwHighDateTime) << 32) | time.dwLowDateTime};
    }

    size_t read_some(char* dest, size_t count) {
        DWORD n = 0;
        if (!::ReadFile(file.handle, dest, static_cast<DWORD>(count), &n, nullptr))
            throw std::runtime_error("cannot read upload source");
        return n;
    }

    void rewind_source() {
        if (!::SetFilePointerEx(file.handle, LARGE_INTEGER{}, nullptr, FILE_BEGIN))
            throw std::runtime_error("cannot rewind upload source");
    }
#else
    int fd = -1;
    ~Impl() { if (fd >= 0) ::close(fd); }

    void open_source(const fs::path& path) {
        if (path.native().find('\0') != std::string::npos)
            throw std::runtime_error("invalid upload source");
        do {
            fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY);
        } while (fd < 0 && errno == EINTR);
        if (fd < 0) throw std::runtime_error("cannot open upload source");
    }

    Stamp stamp() const {
        struct stat info{};
        if (::fstat(fd, &info) < 0 || !S_ISREG(info.st_mode) || info.st_size < 0)
            throw std::runtime_error("expected a regular upload source");
#ifdef __APPLE__
        const auto& time = info.st_mtimespec;
#else
        const auto& time = info.st_mtim;
#endif
        return {static_cast<std::uintmax_t>(info.st_size),
                static_cast<std::uint64_t>(time.tv_sec) * 1000000000 + time.tv_nsec};
    }

    size_t read_some(char* dest, size_t count) {
        ssize_t n;
        do {
            n = ::read(fd, dest, count);
        } while (n < 0 && errno == EINTR);
        if (n < 0) throw std::runtime_error("cannot read upload source");
        return static_cast<size_t>(n);
    }

    void rewind_source() {
        if (::lseek(fd, 0, SEEK_SET) != 0) throw std::runtime_error("cannot rewind upload source");
    }
#endif

    // Return a short block only at EOF, keeping the same boundaries on both passes.
    std::string_view block(size_t wanted) {
        size_t used = 0;
        while (used < wanted) {
            const auto n = read_some(buffer + used, wanted - used);
            if (!n) break;
            used += n;
        }
        return {buffer, used};
    }

    void verify_source() const {
        if ((original.size && original.size != remaining) || stamp() != original)
            throw std::runtime_error("upload source changed");
    }
};

Upload::Upload(const fs::path& path, size_t limit) : impl(std::make_unique<Impl>()) {
    impl->open_source(path);
    impl->original = impl->stamp();
    if (impl->original.size > limit) throw std::runtime_error("upload exceeds size limit");

    // Keep a complete first block as the snapshot, including an empty file.
    if (impl->original.size <= sizeof impl->buffer) {
        const auto wanted = std::min(limit, sizeof impl->buffer);
        const auto bytes = impl->block(wanted);
        char extra;
        if (bytes.size() < wanted || !impl->read_some(&extra, 1)) {
            impl->remaining = bytes.size();
            impl->verify_source();
            impl->digest = sha256(bytes);
            return;
        }
        if (wanted == limit) throw std::runtime_error("upload exceeds size limit");
        if (impl->original.size) throw std::runtime_error("upload source changed");
        // A source reporting zero size can still span multiple blocks.
        impl->rewind_source();
    }

    // Save the SHA-256 of each prefix from the running file digest. Both
    // passes hash each byte once and use identical 128 KiB block boundaries.
    StreamDigest digest;
    while (impl->remaining < limit) {
        const auto wanted = std::min(sizeof impl->buffer, limit - impl->remaining);
        const auto bytes = impl->block(wanted);
        if (bytes.empty()) break;
        digest.update(bytes);
        impl->prefixes.push_back(digest.snapshot());
        impl->remaining += bytes.size();
        if (bytes.size() < wanted) break;
    }
    // A regular file may grow or report zero size despite containing data.
    if (impl->remaining == limit && impl->read_some(impl->buffer, 1))
        throw std::runtime_error("upload exceeds size limit");
    impl->verify_source();
    impl->digest = digest.finish();
    impl->rewind_source();
    impl->recheck.emplace();
}

Upload::~Upload() = default;

const std::string& Upload::digest() const { return impl->digest; }

std::string_view Upload::next() {
    if (!impl->recheck) return {impl->buffer, std::exchange(impl->remaining, 0)};
    if (impl->failed) throw std::runtime_error("upload already failed");
    impl->failed = true;
    const auto wanted = std::min(sizeof impl->buffer, impl->remaining);
    const auto bytes = impl->block(wanted);
    if (bytes.size() != wanted) throw std::runtime_error("upload source changed");
    if (wanted) {
        impl->recheck->update(bytes);
        if (impl->recheck->snapshot() != impl->prefixes[impl->index])
            throw std::runtime_error("upload source changed");
    }
    // Probe before returning even a full final block. Any extra byte invalidates the view.
    if (wanted == impl->remaining &&
        (impl->read_some(impl->buffer, 1) || impl->stamp() != impl->original))
        throw std::runtime_error("upload source changed");
    if (wanted) ++impl->index;
    impl->remaining -= wanted;
    impl->failed = false;
    return bytes;
}
} // namespace sf
