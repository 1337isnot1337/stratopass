#include "sf.hpp"

#include <csignal>
#include <cstdlib>
#include <iostream>
#include <sys/resource.h>
#include <sys/stat.h>
#include <system_error>
#include <unistd.h>

namespace {
namespace fs = std::filesystem;

void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

struct TempDir {
    char path[64] = "/tmp/stratopass-files-XXXXXX";
    TempDir() { check(::mkdtemp(path), "mkdtemp"); }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void expect_failure(auto operation, const char* message) {
    try {
        operation();
    } catch (const std::runtime_error&) {
        return;
    }
    throw std::runtime_error(message);
}

void check_private(const fs::path& path) {
    const auto status = fs::symlink_status(path);
    check(fs::is_regular_file(status), "expected a regular file");
    check(status.permissions() == (fs::perms::owner_read | fs::perms::owner_write),
          "expected mode 0600");
}

void partial_write(const fs::path& path) {
    // The first write can store a prefix. The next must fail with EFBIG.
    struct rlimit original{};
    check(::getrlimit(RLIMIT_FSIZE, &original) == 0, "get file size limit");
    const auto handler = std::signal(SIGXFSZ, SIG_IGN);
    check(handler != SIG_ERR, "ignore SIGXFSZ");
    const struct rlimit small{4096, original.rlim_max};
    check(::setrlimit(RLIMIT_FSIZE, &small) == 0, "lower file size limit");
    std::error_code error;
    try {
        sf::atomic_write(path, std::string(8192, 'x'));
    } catch (const fs::filesystem_error& e) {
        error = e.code();
    }
    check(::setrlimit(RLIMIT_FSIZE, &original) == 0, "restore file size limit");
    check(std::signal(SIGXFSZ, handler) != SIG_ERR, "restore SIGXFSZ");
    check(error == std::errc::file_too_large, "expected partial write failure");
}
} // namespace

int main() try {
    ::umask(0);
    TempDir temp;
    const fs::path dir = temp.path;
    const auto fifo = dir / "fifo";
    check(::mkfifo(fifo.c_str(), 0600) == 0, "mkfifo");
    ::alarm(5); // A blocking open would wait forever for a writer.
    expect_failure([&] { sf::read_file(fifo, 64); }, "read accepted FIFO");
    ::alarm(0);
    expect_failure([&] { sf::read_file(dir, 65536); }, "read accepted directory");
    fs::remove(fifo);

    std::string prefix(16385, 'p');
    prefix[16383] = '\0';
    prefix.back() = '\xff';
#ifdef __linux__
    // procfs reports size zero even though this file contains data.
    check(!sf::read_file("/proc/self/comm", 256).empty(), "empty process name");
    expect_failure([] { sf::read_file("/proc/self/comm", 0); }, "read trusted zero stat size");
    expect_failure([&] { sf::read_file("/proc/self/comm", 0, prefix); },
                   "prefix bypassed zero limit on procfs");
#endif

    const auto file = dir / "data";
    std::string bytes(32769, '\0');
    bytes.front() = '\xff';
    bytes.back() = 'x';
    sf::atomic_write(file, bytes);
    check_private(file);
    expect_failure([&] { sf::read_file(file, bytes.size() - 1); }, "oversized read succeeded");
    check(sf::read_file(file, bytes.size()) == bytes, "exact-limit binary round trip");
    expect_failure([&] { sf::read_file(file, bytes.size() - 1, prefix); },
                   "oversized prefixed read succeeded");
    check(sf::read_file(file, bytes.size(), prefix) == prefix + bytes,
          "exact file limit with binary prefix");
    partial_write(file);
    check(sf::read_file(file, bytes.size()) == bytes, "partial write changed original data");
    check_private(file);

    const auto link = dir / "link";
    fs::create_symlink(file, link);
    sf::atomic_write(link, "new");
    check_private(link);
    check(sf::read_file(link, 3) == "new", "symlink replacement content");
    check(sf::read_file(file, bytes.size()) == bytes, "symlink target modified");
    check(::chmod(file.c_str(), 0666) == 0, "make old file public");
    ::umask(0777);
    sf::atomic_write(file, "");
    ::umask(0);
    check_private(file);
    check(sf::read_file(file, 0).empty(), "empty replacement at zero limit");
    check(sf::read_file(file, 0, prefix) == prefix, "empty file changed prefix at zero limit");
    fs::remove(link);
    fs::remove(file);
    check(fs::is_empty(dir), "temporary file left after write or partial failure");

    const auto blocked = dir / "directory";
    fs::create_directory(blocked);
    expect_failure([&] { sf::atomic_write(blocked, "data"); }, "write replaced directory");
    check(fs::is_directory(blocked), "failed write damaged directory");
    fs::remove(blocked);
    check(fs::is_empty(dir), "temporary file left after failed write");
    return 0;
} catch (const std::exception& e) {
    std::cerr << "files test failed: " << e.what() << '\n';
    return 1;
}
