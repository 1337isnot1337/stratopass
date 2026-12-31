#include "sf.hpp"

#include <cerrno>
#include <fcntl.h>
#include <iostream>
#include <random>
#include <system_error>
#include <unistd.h>
#include <utility>

namespace sf {
namespace {
constexpr size_t limit = 16 * 1024 * 1024;
constexpr size_t digest_size = 64;

// Stdin starts with a NUL-terminated path. The sender then transmits the
// SHA-256 hex digest and raw file bytes. A push gets just the digest back.
constexpr auto helper = R"py(
import hashlib, os, secrets, stat, sys

action, limit = sys.argv[1], int(sys.argv[2])
path, sep, body = sys.stdin.buffer.read(4096 + 64 + limit + 1).partition(b"\0")
if not sep or not 0 < len(path) < 4096:
    sys.exit(1)

if action == "push":
    data = body[64:]
    digest = hashlib.sha256(data).hexdigest().encode()
    if len(data) > limit or body[:64] != digest:
        sys.exit(1)
    parent, name = os.path.split(path)
    os.chdir(parent or b".")
    temp = ".sf-" + secrets.token_hex(16)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as dst:
            dst.write(data)
            dst.flush()
            os.fsync(dst.fileno())
        os.link(temp, name)
    except FileExistsError:
        sys.exit(17)
    finally:
        os.unlink(temp)
    sys.stdout.buffer.write(digest)
else:
    if body:
        sys.exit(1)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            sys.exit(3)
        data = src.read(limit + 1)
    if len(data) > limit:
        sys.exit(3)
    sys.stdout.buffer.write(hashlib.sha256(data).hexdigest().encode())
    sys.stdout.buffer.write(data)
)py";

// Publish by hard link in the same directory. Even a dangling symlink or a
// competing writer appearing during the transfer must win over our new file.
void publish(const fs::path& path, const std::string& data) {
    struct Fd {
        int fd;
        ~Fd() { if (fd >= 0) ::close(fd); }
    };
    const auto parent = path.has_parent_path() ? path.parent_path() : fs::path(".");
    const auto name = path.filename();
    Fd dir{::open(parent.c_str(), O_DIRECTORY | O_PATH | O_CLOEXEC)};
    if (dir.fd < 0) throw std::system_error(errno, std::generic_category(), "open destination directory");
    std::random_device rng;
    const auto temp = ".sf-" + std::to_string(rng()) + "-" + std::to_string(rng());
    Fd file{::openat(dir.fd, temp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600)};
    if (file.fd < 0) throw std::system_error(errno, std::generic_category(), "create transfer file");
    try {
        for (size_t offset = 0; offset < data.size();) {
            const ssize_t n = ::write(file.fd, data.data() + offset, data.size() - offset);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) throw std::system_error(n < 0 ? errno : EIO, std::generic_category(), "write");
            offset += static_cast<size_t>(n);
        }
        if (::fsync(file.fd) < 0 || ::close(std::exchange(file.fd, -1)) < 0)
            throw std::system_error(errno, std::generic_category(), "finish transfer file");
        if (::linkat(dir.fd, temp.c_str(), dir.fd, name.c_str(), 0) < 0)
            throw std::system_error(errno, std::generic_category(), "create destination");
    } catch (...) {
        ::unlinkat(dir.fd, temp.c_str(), 0);
        throw;
    }
    if (::unlinkat(dir.fd, temp.c_str(), 0) < 0)
        throw std::system_error(errno, std::generic_category(), "remove transfer file");
}
} // namespace

int transfer(const std::string& action, const Args& args) {
    const bool push = action == "push";
    if ((!push && action != "pull") || args.size() != 4 || args[0] != "-w")
        throw std::invalid_argument("expected push|pull -w SSH_ALIAS SOURCE DEST");
    const auto& host = args[1];
    constexpr auto allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-";
    if (host.empty() || host.find_first_of("_.-") == 0 ||
        host.find_first_not_of(allowed) != std::string::npos)
        throw std::invalid_argument("SSH requires a named host alias");
    for (size_t i : {2, 3}) {
        if (args[i].empty() || args[i].size() >= 4096 || args[i].find('\0') != std::string::npos)
            throw std::invalid_argument("invalid transfer path");
    }
    const auto name = fs::path(args[3]).filename();
    if (name.empty() || name == "." || name == "..")
        throw std::invalid_argument("expected a destination filename");

    // Let OpenSSH resolve the explicit alias. No file name reaches a shell.
    Proc p;
    p.timeout = 300;
    p.limit = push ? 4096 : digest_size + limit;
    p.args = {"ssh", "-T", "-S", "none", "-o", "BatchMode=yes", "-o", "ForwardAgent=no",
              "-o", "ClearAllForwardings=yes", "-o", "ForwardX11=no",
              "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=30",
              "-o", "RemoteCommand=none", "-o", "SessionType=default",
              "-o", "ForkAfterAuthentication=no", "-o", "StdinNull=no", "--", host,
              "exec " + shell_join({"python3", "-I", "-S", "-c", helper, action, std::to_string(limit)})};
    p.input = args[push ? 3 : 2] + '\0';
    std::string digest;
    if (push) {
        const auto data = read_file(args[2], limit);
        digest = sha256(data);
        p.input += digest;
        p.input += data;
    }

    auto result = execute(p);
    if (push && result.code == 17) throw std::runtime_error("remote destination already exists");
    if (!push && result.code == 3)
        throw std::runtime_error("expected a regular remote file of at most 16 MiB");
    if (result.code != 0 || result.timed_out || result.cancelled || result.truncated)
        throw std::runtime_error(push ? "SSH push unconfirmed, check remote destination" : "SSH pull failed");
    if (push) {
        if (result.out != digest) throw std::runtime_error("SSH push checksum not confirmed");
    } else {
        digest = result.out.substr(0, digest_size);
        result.out.erase(0, digest_size);
        if (digest != sha256(result.out)) throw std::runtime_error("SSH pull checksum mismatch");
        publish(args[3], result.out);
    }
    std::cout << digest << '\n';
    return 0;
}
} // namespace sf
