#include "sf.hpp"
#include <unistd.h>

#include <chrono>
#include <cstdlib>
#include <iostream>
#ifdef __linux__
#include <sys/prctl.h>
#include <sys/wait.h>
#endif
#include <system_error>
#include <vector>

namespace {
namespace fs = std::filesystem;
using namespace std::chrono_literals;

struct TempDir {
    fs::path path;
    TempDir() {
        auto pattern = (fs::canonical(fs::temp_directory_path()) / "sf-packet-XXXXXX").string();
        if (!::mkdtemp(pattern.data())) throw std::runtime_error("mkdtemp failed");
        path = pattern;
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void check(const sf::Job& j, int code, const std::string& out, const std::string& err,
           [[maybe_unused]] bool expect_orphan = false) {
    sf::json expected = {{"job", j.id}, {"exit", code}};
    auto stream = [&](const std::string& name, const std::string& bytes) {
        const auto limit = static_cast<size_t>(j.tail);
        const auto dropped = bytes.size() > limit ? bytes.size() - limit : 0;
        const auto tail = bytes.substr(dropped);
        expected[name] = sf::b64_encode(tail);
        expected[name + "_sha256"] = sf::sha256(tail);
        expected[name + "_dropped"] = dropped;
    };
    stream("stdout", out);
    stream("stderr", err);

    std::vector<sf::Args> commands = {
        {"python3", "-I", "-c", sf::python_source(j)},
        {"/bin/sh", "-c", sf::remote_command(j)},
    };
    if (j.provider == "codex-agent") {
        const auto prompt = sf::make_prompt(j);
        const auto start = prompt.find("python3 -I - <<");
        if (start == std::string::npos) throw std::runtime_error("missing Codex heredoc");
        commands.push_back({"/bin/sh", "-c", prompt.substr(start)});
    }
    // A remote worker cannot access the original script.
    if (!j.script.empty()) fs::remove(j.script);
    for (const auto& args : commands) {
        sf::Proc p;
        p.args = args;
        p.cwd = j.dir;
        p.input = "only the wrapper should see this\n";
        p.timeout = 10;
        const auto context = j.id + " via " + args.front();
        const auto start = std::chrono::steady_clock::now();
        const auto result = sf::execute(p);
#ifdef __linux__
        if (expect_orphan) {
            // The wrapper reaps the leader. Only its orphaned sleeper remains.
            int status;
            if (::waitpid(-1, &status, 0) < 0 || !WIFSIGNALED(status))
                throw std::runtime_error(context + " did not kill the descendant");
        }
#endif
        const auto elapsed = std::chrono::steady_clock::now() - start;
        if (code == 124 && (elapsed < 900ms || elapsed >= 4s))
            throw std::runtime_error(context + " missed the one-second deadline");
        if (result.code != 0 || result.timed_out || result.cancelled || result.truncated ||
            !result.err.empty())
            throw std::runtime_error(context + " wrapper failed, exit " +
                                     std::to_string(result.code) + "\n" + result.err);
        if (fs::exists(j.dir / "expanded") || fs::exists(fs::path(j.cwd) / "expanded"))
            throw std::runtime_error(context + " expanded a shell argument");
        const auto receipt = sf::json::parse(result.out);
        if (receipt != expected || !receipt.at("exit").is_number_unsigned() ||
            !receipt.at("stdout_dropped").is_number_unsigned() ||
            !receipt.at("stderr_dropped").is_number_unsigned())
            throw std::runtime_error(context + " expected " + expected.dump() +
                                     "\nreceived " + result.out);
    }
}
} // namespace

int main() try {
    // Match the fixed shell-hello workload in benchmarks/prompt_size.py.
    sf::Job hello;
    hello.id = "0123456789abcdef";
    hello.provider = "codex-agent";
    hello.timeout = 120;
    hello.tail = 512;
    hello.argv = {"/bin/sh", "-c", "printf 'hello\\n'"};
    const auto bytes = sf::make_prompt(hello).size();
    if (bytes > 1120)
        throw std::runtime_error("Codex shell-hello prompt exceeds 1120 bytes (" +
                                 std::to_string(bytes) + " bytes)");

    TempDir temp;
    sf::Job j;
    j.dir = temp.path;
    j.timeout = 5;
    j.cwd = (temp.path / "work ' $HOME").string();
    fs::create_directory(j.cwd);
    sf::atomic_write(fs::path(j.cwd) / "glob-match", "");
    const sf::Args odd = {"", "two words", "'\"\\", "a\nb", "$HOME", "*", "$(touch expanded)",
                          "--", "\x80\xff", ""};
    std::string exact;
    for (const auto& arg : odd) exact += arg + '\0';

    j.id = "argv";
    j.argv = {"python3", "-I", "-c", R"py(
import os, sys
if os.read(0, 1):
    sys.exit(91)
for arg in sys.argv[1:]:
    sys.stdout.buffer.write(os.fsencode(arg) + b'\0')
sys.stderr.buffer.write(os.getcwdb())
)py"};
    j.argv.insert(j.argv.end(), odd.begin(), odd.end());
    check(j, 0, exact, j.cwd);

    j.id = "packed";
    j.argv.push_back(std::string(4000, 'x'));
    if (sf::python_source(j).find("decompress(") == std::string::npos)
        throw std::runtime_error("compressible arguments were not packed");
    j.tail = 8192;
    check(j, 0, exact + std::string(4000, 'x') + '\0', j.cwd);

    j.id = "script";
    j.script = (temp.path / "test ' script.sh").string();
    sf::atomic_write(j.script, "#" + std::string(10000, 'a') + "\n" + R"sh(if IFS= read -r line; then exit 92; fi
printf '%s\000' "$@"
printf 'script stderr' >&2
exit 37
)sh");
    j.argv = odd;
    if (sf::python_source(j).find("tempfile") != std::string::npos)
        throw std::runtime_error("small scripts must work on read-only VMs");
    check(j, 37, exact, "script stderr");

    j.id = "dash-script";
    sf::atomic_write(j.script, R"sh(-/ 2>/dev/null || printf '%s' "$1")sh");
    j.argv = {"-arg"};
    check(j, 0, "-arg", "");

    // The inner PY must not terminate the prompt's shell heredoc.
    auto readable = j;
    readable.id = "utf8-script";
    readable.provider = "codex-agent";
    readable.argv = {"two words"};
    sf::atomic_write(readable.script,
                     "IFS= read -r line <<'PY'\n"
                     "東京\tC:\\temp\\file $HOME\n"
                     "PY\n"
                     "printf 'this-is-readable:%s\\n' \"$line\"\n"
                     "printf '%s' \"$1\" >&2\n");
    const auto prompt = sf::make_prompt(readable);
    if (prompt.find("this-is-readable") == std::string::npos || prompt.find("東京") == std::string::npos)
        throw std::runtime_error("Codex prompt obscured a printable UTF-8 script");
    check(readable, 0, "this-is-readable:東京\tC:\\temp\\file $HOME\n", "two words");

    j.id = "large-script";
    sf::atomic_write(j.script, "#" + std::string(200000, 'x') + "\nprintf '%s' \"$1\"\n");
    j.argv = {"large argument"};
    check(j, 0, "large argument", "");

    j.id = "tails";
    j.script.clear();
    j.argv = {"python3", "-I", "-c", R"py(
import sys
sys.stdout.buffer.write(b'x' * 140000 + b'\0\xffout')
sys.stderr.buffer.write(b'y' * 90000 + b'err\x80\0')
)py"};
    for (int limit : {0, 7}) {
        j.tail = limit;
        check(j, 0, std::string(140000, 'x') + std::string("\0\xffout", 5),
              std::string(90000, 'y') + std::string("err\x80\0", 5));
    }

    j.id = "timeout";
    j.timeout = 1;
    j.tail = 7;
    j.argv = {"/bin/sh", "-c", "printf started; exec sleep 5"};
    check(j, 124, "started", "");

    // EOF on both pipes must not turn the final wait into an unbounded one.
    j.id = "closed-pipes";
    j.argv = {"/bin/sh", "-c", "printf closed; exec sleep 6 >&- 2>&-"};
    check(j, 124, "closed", "");

#ifdef __linux__
    // Adopt and reap the sleeper even if a broken wrapper lets it run to completion.
    if (::prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0)
        throw std::runtime_error("set child subreaper failed");
#endif
    j.id = "inherited-pipes";
    j.argv = {"python3", "-I", "-c", R"py(
import os, time
if os.fork():
    os._exit(0)
os.write(1, b'orphan')
time.sleep(6)
)py"};
    check(j, 124, "orphan", "", true);
    return 0;
} catch (const std::exception& e) {
    std::cerr << "packet test failed: " << e.what() << '\n';
    return 1;
}
