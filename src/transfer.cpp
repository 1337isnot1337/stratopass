#include "accounts.hpp"
#include "transfer_stream.hpp"

#include <algorithm>
#include <iostream>
#include <string_view>

namespace sf {
namespace {
constexpr size_t limit = 16 * 1024 * 1024;
constexpr size_t digest_size = 64;

// Stdin starts with a NUL-terminated path. The sender then transmits the
// digest and raw bytes for pushes. Pulls put the digest last so the remote
// helper can stream a file in a single pass.
constexpr auto helper = R"py(
import hashlib, os, stat, sys

action, limit = sys.argv[1], int(sys.argv[2])
stream = sys.stdin.buffer
# Cover the longest path and digest, retaining any payload read with them.
request = stream.read(4096 + (64 if action == "push" else 1))
end = request.find(b"\0", 0, 4096)
if end <= 0:
    sys.exit(1)
path = request[:end]
body = memoryview(request)[end + 1:]

if action == "push":
    if len(body) < 64:
        sys.exit(1)
    parent, name = os.path.split(path)
    os.chdir(parent or b".")
    if os.path.lexists(name):
        sys.exit(17)
    import secrets
    temp = ".sf-" + secrets.token_hex(16)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as dst:
            checksum = hashlib.sha256()
            block = memoryview(bytearray(128 * 1024))
            chunk = body[64:]
            left = limit
            while True:
                if len(chunk) > left:
                    sys.exit(1)
                checksum.update(chunk)
                dst.write(chunk)
                left -= len(chunk)
                # Probe one byte past the cap, even at an exact block boundary.
                n = stream.readinto(block[:left + 1])
                if n is None:
                    sys.exit(1)
                if n == 0:
                    break
                chunk = block[:n]
            digest = checksum.hexdigest().encode()
            if body[:64] != digest:
                sys.exit(1)
            dst.flush()
            os.fsync(dst.fileno())
        # Link without replacing a destination created during the upload.
        os.link(temp, name)
    except FileExistsError:
        sys.exit(17)
    finally:
        os.unlink(temp)
    sys.stdout.buffer.write(b"OK " + digest)
else:
    if body:
        sys.exit(1)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 <= info.st_size <= limit:
            sys.exit(3)
        checksum = hashlib.sha256()
        block = memoryview(bytearray(128 * 1024))
        left = limit
        while True:
            n = src.readinto(block[:left + 1])
            if n is None or n > left:
                sys.exit(3)
            if not n:
                break
            chunk = block[:n]
            checksum.update(chunk)
            sys.stdout.buffer.write(chunk)
            left -= n
        final = os.fstat(fd)
        if ((info.st_size and limit - left != info.st_size) or
            info.st_size != final.st_size or info.st_mtime_ns != final.st_mtime_ns):
            sys.exit(4)
    sys.stdout.buffer.write(checksum.hexdigest().encode())
)py";

} // namespace

int transfer(const std::string& action, const Args& args) {
    const bool push = action == "push";
    if ((!push && action != "pull") || args.size() != 4 ||
        (args[0] != "-w" && args[0] != "--account"))
        throw std::invalid_argument("expected push|pull (-w SSH_ALIAS | --account NAME) SOURCE DEST");
    Job target;
    if (args[0] == "--account") {
        target = load_account(args[1], nullptr);
        if (target.provider != "ssh" && target.provider != "codex")
            throw std::invalid_argument("transfers require an ssh or codex account");
    } else {
        target.workspace = args[1];
    }
    for (size_t i : {2, 3}) {
        if (args[i].empty() || args[i].size() >= 4096 || args[i].find('\0') != std::string::npos)
            throw std::invalid_argument("invalid transfer path");
    }
    // Decode only the local UTF-8 path. Remote names still use POSIX separators.
    const auto& arg = args[push ? 2 : 3];
#ifdef _WIN32
    const fs::path local{std::u8string(arg.begin(), arg.end())};
#else
    const fs::path local{arg};
#endif
    const auto invalid = [](const auto& name) {
        return name.empty() || name == "." || name == "..";
    };
    if (push ? invalid(args[3].substr(args[3].rfind('/') + 1)) : invalid(local.filename()))
        throw std::invalid_argument("expected a destination filename");
    // Avoid downloading an unusable file. Publication still refuses replacement.
    if (!push && fs::exists(fs::symlink_status(local)))
        throw std::runtime_error("local destination already exists");

    // Let OpenSSH resolve the explicit alias. No file name reaches a shell.
    Proc p;
    p.timeout = 300;
    // Give each sink one byte past the cap so an invalid reply can stop
    // SSH immediately. Count diagnostics without retaining up to 16 MiB.
    const auto failure = push ? "SSH push unconfirmed, check remote destination" : "SSH pull failed";
    const size_t cap = push ? 4096 : digest_size + limit;
    p.limit = cap + 1;
    const auto bounded = [failure](size_t left, auto consume) {
        return [failure, left, consume](std::string_view bytes) mutable {
            if (bytes.size() > left) throw std::runtime_error(failure);
            left -= bytes.size();
            consume(bytes);
        };
    };
    p.stderr_sink = bounded(cap, [](std::string_view) {});
    p.args = ssh_args(target);
    p.args.push_back("exec " + shell_join({"python3", "-I", "-S", "-c", helper, action, std::to_string(limit)}));
    p.input = args[push ? 3 : 2] + '\0';
    std::optional<Upload> upload;
    std::optional<Download> download;
    std::optional<StreamDigest> checksum;
    std::string digest, ack;
    bool input_complete = false;
    if (push) {
        upload.emplace(local, limit);
        digest = upload->digest();
        p.input += digest;
        p.next_input = [&] {
            auto block = upload->next();
            input_complete = block.empty();
            return block;
        };
        // Only "OK " and the digest are legal on stdout.
        p.stdout_sink = bounded(3 + digest_size, [&](std::string_view bytes) { ack.append(bytes); });
    } else {
        download.emplace(local);
        checksum.emplace();
        digest.reserve(digest_size);
        p.stdout_sink = bounded(cap, [&](std::string_view bytes) {
            // Only the final 64 bytes can still belong to the checksum.
            const auto payload = [&](std::string_view part) {
                if (part.empty()) return;
                checksum->update(part);
                download->write(part);
            };
            const auto total = digest.size() + bytes.size();
            if (total > digest_size) {
                const auto confirmed = total - digest_size;
                const auto buffered = std::min(confirmed, digest.size());
                payload(std::string_view(digest).substr(0, buffered));
                digest.erase(0, buffered);
                payload(bytes.substr(0, confirmed - buffered));
                bytes.remove_prefix(confirmed - buffered);
            }
            digest.append(bytes);
        });
    }

    // Claim after local validation, immediately before starting the transport.
    const auto slot = target.account.empty() ? nullptr : claim_account(target);
    const auto result = execute(p);
    if (push && result.code == 17) throw std::runtime_error("remote destination already exists");
    if (!push && result.code == 3)
        throw std::runtime_error("expected a regular remote file of at most 16 MiB");
    if (!push && result.code == 4) throw std::runtime_error("remote file changed during pull");
    if (result.code != 0 || result.timed_out || result.cancelled || result.truncated)
        throw std::runtime_error(failure);
    if (push) {
        if (!input_complete || ack != "OK " + digest)
            throw std::runtime_error("SSH push checksum not confirmed");
    } else {
        if (digest.size() != digest_size || checksum->finish() != digest)
            throw std::runtime_error("SSH pull checksum mismatch");
        download->publish();
    }
    std::cout << digest << '\n';
    return 0;
}
} // namespace sf
