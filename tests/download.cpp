#include "transfer_stream.hpp"

#include <iostream>
#include <random>
#include <stdexcept>
#include <system_error>
#ifdef _WIN32
#include "windows_host.hpp"
#else
#include <sys/stat.h>
#endif

namespace {
namespace fs = std::filesystem;

void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

struct TempDir {
    fs::path path;
    TempDir() {
        std::random_device rng;
        path = fs::temp_directory_path() /
               ("sf-download-" + std::to_string(rng()) + "-" + std::to_string(rng()));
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

void expect_conflict(auto operation) {
    try {
        operation();
    } catch (const std::runtime_error&) {
        return;
    }
    throw std::runtime_error("accepted an existing download destination");
}

void expect_closed(auto operation, const char* message) {
    try {
        operation();
    } catch (const std::logic_error&) {
        return;
    }
    throw std::runtime_error(message);
}

void verify(const fs::path& path, std::string_view expected) {
    check(fs::is_regular_file(fs::symlink_status(path)), "missing or unsafe destination");
    check(sf::read_file(path, expected.size()) == expected, "destination bytes changed");
    check(fs::remove(path) && fs::is_empty(path.parent_path()), "left a staging file");
}
} // namespace

int main() try {
    using namespace std::string_literals;
    TempDir temp;
    auto dir = temp.path;
#ifdef _WIN32
    // Create the test directory with a private ACL inside our exclusive root.
    dir /= "private";
    sf::private_dir(dir, true);
#endif
    const auto dest = dir / "download data.bin";
    {
        sf::Download abandoned(dest);
        abandoned.write("partial");
        check(!fs::exists(dest), "partial download became visible");
    }
    check(fs::is_empty(dir), "abandoned download left files behind");

    sf::atomic_write(dest, "original");
    expect_conflict([&] {
        sf::Download existing(dest);
        existing.write("replacement");
        existing.publish();
    });
    verify(dest, "original");

    {
        sf::Download pending(dest);
        pending.write("first");
        check(!fs::exists(dest), "download reserved the destination");
        sf::atomic_write(dest, "other writer");
        pending.write("last");
        expect_conflict([&] { pending.publish(); });
    }
    verify(dest, "other writer");

    {
        sf::Download empty(dest);
        check(!fs::exists(dest), "empty download became visible before publication");
        empty.publish();
        expect_closed([&] { empty.publish(); }, "published an empty download twice");
    }
    verify(dest, "");

    const auto first = "\0\xff\r\n"s;
    // Cross the Windows write boundary with a distinguishable final chunk.
    const auto middle = std::string(1024 * 1024, 'x') + "suffix!";
    const auto last = "\x1a\x80\0"s;
    const auto expected = first + middle + last;
    {
        sf::Download file(dest);
        file.write(first);
        file.write({});
        file.write(middle);
        file.write(last);
        check(!fs::exists(dest), "download became visible before publication");
        file.publish();
        check(sf::read_file(dest, expected.size()) == expected, "publish did not expose all bytes");
        expect_closed([&] { file.write("late"); }, "accepted a write after publication");
        expect_closed([&] { file.write({}); }, "accepted an empty write after publication");
        expect_closed([&] { file.publish(); }, "published a download twice");
    }
    verify(dest, expected);
} catch (const std::exception& e) {
    std::cerr << "download test failed: " << e.what() << '\n';
    return 1;
}
