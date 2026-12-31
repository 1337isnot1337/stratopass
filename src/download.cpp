#ifndef _WIN32
#include "transfer_stream.hpp"

#include <cerrno>
#include <fcntl.h>
#include <random>
#include <system_error>
#include <unistd.h>
#include <utility>

namespace sf {
struct Download::Impl {
    fs::path name;
    std::string temp;
    int dir = -1;
    int file = -1;

    ~Impl() {
        if (!temp.empty()) ::unlinkat(dir, temp.c_str(), 0);
        if (file >= 0) ::close(file);
        if (dir >= 0) ::close(dir);
    }
};

Download::Download(const fs::path& path) : impl(std::make_unique<Impl>()) {
    impl->name = path.filename();
    if (path.native().find('\0') != std::string::npos || impl->name.empty() ||
        impl->name == "." || impl->name == "..")
        throw std::invalid_argument("invalid download destination");

    // Creation, publication and cleanup must use the same directory even if it moves.
    const auto parent = path.has_parent_path() ? path.parent_path() : fs::path(".");
#if defined(O_PATH)
    constexpr int access_mode = O_PATH;
#elif defined(O_SEARCH)
    constexpr int access_mode = O_SEARCH;
#else
    constexpr int access_mode = O_RDONLY;
#endif
    impl->dir = ::open(parent.c_str(), access_mode | O_DIRECTORY | O_CLOEXEC);
    if (impl->dir < 0)
        throw std::system_error(errno, std::generic_category(), "open destination directory");

    std::random_device rng;
    for (int attempt = 0; attempt < 128; ++attempt) {
        auto temp = ".sf-" + std::to_string(rng()) + "-" + std::to_string(rng());
        if (temp == impl->name.native()) continue;
        impl->file = ::openat(impl->dir, temp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
        if (impl->file >= 0) {
            impl->temp.swap(temp); // Only unlink entries we created.
            return;
        }
        if (errno != EEXIST)
            throw std::system_error(errno, std::generic_category(), "create transfer file");
    }
    throw std::system_error(EEXIST, std::generic_category(), "create transfer file");
}

Download::~Download() = default;

void Download::write(std::string_view data) {
    if (!impl) throw std::logic_error("download is closed");
    while (!data.empty()) {
        const auto n = ::write(impl->file, data.data(), data.size());
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            const int error = n < 0 ? errno : EIO;
            impl.reset();
            throw std::system_error(error, std::generic_category(), "write download");
        }
        data.remove_prefix(static_cast<size_t>(n));
    }
}

void Download::publish() {
    if (!impl) throw std::logic_error("download is closed");
    auto state = std::move(impl);
    while (::fsync(state->file) < 0) {
        if (errno != EINTR)
            throw std::system_error(errno, std::generic_category(), "finish transfer file");
    }
    if (::close(std::exchange(state->file, -1)) < 0)
        throw std::system_error(errno, std::generic_category(), "close transfer file");

    // A competing writer or even a dangling symlink at the destination wins.
    if (::linkat(state->dir, state->temp.c_str(), state->dir, state->name.c_str(), 0) < 0)
        throw std::system_error(errno, std::generic_category(), "create destination");
    while (::unlinkat(state->dir, state->temp.c_str(), 0) < 0) {
        if (errno != EINTR)
            throw std::system_error(errno, std::generic_category(),
                                    "destination published, temporary file cleanup failed");
    }
    state->temp.clear();
}
} // namespace sf
#endif
