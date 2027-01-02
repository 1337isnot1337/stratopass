#include "sf.hpp"
#include <unistd.h>

#include <chrono>
#include <cstdlib>
#include <iostream>
#include <memory>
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

void check_compressed_output(const std::string& provider) {
    TempDir temp;
    sf::Job job;
    job.id = "compressed-output";
    job.provider = provider;
    job.capture = provider != "gemini";
    job.dir = temp.path;
    job.tail = 8192;
    job.timeout = 5;
    job.argv = {"python3", "-I", "-c",
                "import sys;sys.stdout.buffer.write(b'x'*9000);sys.stderr.buffer.write(b'ok');sys.exit(23)"};
    const auto source = sf::python_source(job);
    for (bool missing : {false, true}) {
        sf::Proc p;
        p.args = {"python3", "-I", "-c", (missing ? "import sys;sys.modules['zlib']=None\n" : "") + source};
        p.cwd = job.dir;
        p.timeout = 10;
        const auto result = sf::execute(p);
        if (result.code || !result.err.empty()) throw std::runtime_error(provider + " output wrapper failed");
        const auto reply = sf::json::parse(result.out);
        if (!reply.contains(missing ? "stdout" : "stdout_zlib") || !reply.contains("stderr") ||
            reply.at("stdout_dropped") != 808 || sf::import_receipt(job, result.out).code != 23 ||
            sf::read_file(job.dir / "stdout", 8192) != std::string(8192, 'x') ||
            sf::read_file(job.dir / "stderr", 8192) != "ok")
            throw std::runtime_error(provider + " output changed with optional zlib");
    }
}

void check(const sf::Job& j, int code, const std::string& out, const std::string& err,
           [[maybe_unused]] bool expect_orphan = false) {
    const bool compact = j.provider == "codex-agent";
    const auto limit = static_cast<size_t>(j.tail);
    const auto od = out.size() > limit ? out.size() - limit : 0;
    const auto ed = err.size() > limit ? err.size() - limit : 0;
    const auto stdout_tail = out.substr(od);
    const auto stderr_tail = err.substr(ed);
    const auto o = sf::b64_encode(stdout_tail);
    const auto e = sf::b64_encode(stderr_tail);
    sf::json expected = {{"job", j.id}, {"exit", code}};
    if (compact) {
        // Build the digest input from the expected streams, independent of the emitted JSON.
        const auto fields = j.id + '\n' + std::to_string(code) + '\n' + o + '\n' +
                            std::to_string(od) + '\n' + e + '\n' + std::to_string(ed);
        expected.update({{"o", o}, {"od", od}, {"e", e}, {"ed", ed}, {"h", sf::sha256_base64(fields)}});
    } else {
        expected.update({{"stdout", o}, {"stdout_dropped", od}, {"stdout_sha256", sf::sha256(stdout_tail)},
                         {"stderr", e}, {"stderr_dropped", ed}, {"stderr_sha256", sf::sha256(stderr_tail)}});
    }

    std::vector<sf::Args> commands = {
        {"python3", "-I", "-c", sf::python_source(j)},
        {"/bin/sh", "-c", sf::remote_command(j)},
    };
    if (compact) {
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
            !receipt.at(compact ? "od" : "stdout_dropped").is_number_unsigned() ||
            !receipt.at(compact ? "ed" : "stderr_dropped").is_number_unsigned())
            throw std::runtime_error(context + " expected " + expected.dump() +
                                     "\nreceived " + result.out);
    }
}

// Stop at Popen before a child can write into its own stdin pipe. The
// separate round-trip exercises the real child under output pressure.
void check_stdin_at_spawn(const sf::Job& j) {
    sf::Proc p;
    p.timeout = 5;
    p.args = {"python3", "-I", "-c", R"py(
import os, subprocess, sys
readers = set()
def track_pipe(create=os.pipe):
    r, w = create()
    readers.add(r)
    return r, w

def probe(*args, stdin, **kwargs):
    expected = sys.stdin.buffer.read()
    if 0 < len(expected) <= 512:
        fd = stdin if isinstance(stdin, int) else stdin.fileno()
        assert fd in readers
        os.set_blocking(fd, False)
        assert os.read(fd, 513) == expected
        assert os.read(fd, 1) == b""
    else:
        assert stdin == (subprocess.PIPE if expected else subprocess.DEVNULL)
    print("ready")
    raise SystemExit

os.pipe = track_pipe
subprocess.Popen = probe
)py" + sf::python_source(j)};
    const auto result = sf::execute(p, *j.stdin_body);
    if (result.code != 0 || result.timed_out || result.out != "ready\n" || !result.err.empty())
        throw std::runtime_error(j.id + " unexpected stdin at spawn\n" + result.err);
}

void check_claude_packet() {
    TempDir temp;
    sf::Job j;
    j.dir = temp.path;
    j.id = "1234567890abcdef";
    j.provider = "claude";
    j.timeout = 5;
    j.tail = 4;
    j.script = (j.dir / "private.sh").string();
    sf::atomic_write(j.script, R"sh(printf 'private-script' >> ran
cat >> ran
printf 'skip\000\377ok'
printf 'longererr\n' >&2
exit 37
)sh");

    // Only the generated wrapper reaches the VM. Keep the payload out of the prompt.
    const auto prompt = sf::make_prompt(j);
    j.stdin_body = std::make_shared<const std::string>("private-input\0\xff", 15);
    if (sf::make_prompt(j) != prompt) throw std::runtime_error("Claude prompt depended on input");
    const auto source = sf::python_source(j);
    if (prompt.find("python3 -I -B stratopass_job.py") == std::string::npos)
        throw std::runtime_error("Claude prompt omitted the wrapper command");
    if (prompt.find("private-script") != std::string::npos ||
        source.find("private-script") != std::string::npos)
        throw std::runtime_error("Claude prompt or wrapper exposed the literal script");
    sf::atomic_write(j.dir / "stratopass_job.py", source);
    fs::remove(j.script);

    sf::Proc p;
    p.cwd = j.dir;
    p.args = {"python3", "-I", "-B", "stratopass_job.py"};
    p.timeout = 10;
    const auto denied = [&] {
        const auto result = sf::execute(p);
        if (result.code != 125 || !result.out.empty() || !result.err.empty() || fs::exists(j.dir / "ran"))
            throw std::runtime_error("Claude packet failed its remote execution guard");
    };
    p.unset = {"CLAUDE_CODE_REMOTE"};
    denied();
    p.unset.clear();
    p.environment["CLAUDE_CODE_REMOTE"] = "false";
    denied();
    p.environment["CLAUDE_CODE_REMOTE"] = "true";
    const auto result = sf::execute(p);
    if (result.code != 0 || result.timed_out || result.cancelled || result.truncated || !result.err.empty() ||
        sf::read_file(j.dir / "ran", 64) != "private-script" + *j.stdin_body)
        throw std::runtime_error("Claude packet did not run the script exactly once");

    const auto receipt = sf::json::parse(result.out);
    if (receipt.size() != 7 || !receipt.contains("h"))
        throw std::runtime_error("Claude packet did not emit a compact receipt");
    const auto outcome = sf::import_receipt(j, result.out);
    if (outcome.state != "failed" || outcome.code != 37 ||
        sf::read_file(j.dir / "stdout", 4) != std::string("\0\xffok", 4) ||
        sf::read_file(j.dir / "stderr", 4) != "err\n" ||
        !outcome.receipt || !outcome.receipt->logs_sha256.empty() ||
        outcome.receipt->out_dropped != 4 || outcome.receipt->err_dropped != 6)
        throw std::runtime_error("Claude compact receipt changed the result");

    // Only the wrapper gets input. Empty stdout must stay distinct from truncated stderr.
    j.id = "0123456789abcdef";
    j.stdin_body.reset();
    j.script.clear();
    j.argv = {"/bin/sh", "-c", "if IFS= read -r line; then exit 92; fi; printf 'skipTAIL' >&2"};
    sf::atomic_write(j.dir / "stratopass_job.py", sf::python_source(j));
    p.input = "wrapper input\n";
    const auto single = sf::execute(p);
    const auto r = sf::json::parse(single.out);
    if (single.code != 0 || !single.err.empty() || sf::import_receipt(j, single.out).code != 0 ||
        r.at("o") != "" || r.at("od") != 0 || r.at("e") != sf::b64_encode("TAIL") || r.at("ed") != 4)
        throw std::runtime_error("Claude packet leaked stdin or mishandled a single output stream");
}
} // namespace

int main() try {
    check_claude_packet();
    for (const auto* provider : {"gemini", "codex", "ssh"}) check_compressed_output(provider);

    // Match the fixed shell-hello workload in benchmarks/prompt_size.py.
    sf::Job hello;
    hello.id = "0123456789abcdef";
    hello.provider = "codex-agent";
    hello.timeout = 120;
    hello.tail = 512;
    hello.argv = {"/bin/sh", "-c", "printf 'hello\\n'"};
    const auto no_input = sf::make_prompt(hello);
    hello.stdin_body = std::make_shared<const std::string>();
    if (sf::make_prompt(hello) != no_input)
        throw std::runtime_error("empty stdin added packet overhead");
    const auto check_size = [&](int limit, std::size_t budget) {
        hello.tail = limit;
        const auto bytes = sf::make_prompt(hello).size();
        if (bytes > budget)
            throw std::runtime_error("Codex shell-hello prompt at tail " + std::to_string(limit) +
                                     " exceeds " + std::to_string(budget) + " bytes (" +
                                     std::to_string(bytes) + " bytes)");
    };
    check_size(0, 1029);
    check_size(64, 1115);
    check_size(512, 1116);

    // Match the --stdin JSON sample in benchmarks/prompt_size.py.
    auto cat = hello;
    cat.tail = 512;
    cat.argv = {"/bin/cat"};
    cat.stdin_body = std::make_shared<const std::string>(
        R"json({"job":"build","target":"linux","flags":["-O2","-g"],"jobs":4})json" "\n");
    const auto cat_prompt = sf::make_prompt(cat);
    if (cat_prompt.size() > 1305 || cat_prompt.find(sf::b64_encode(*cat.stdin_body)) == std::string::npos)
        throw std::runtime_error("Codex stdin prompt grew or lost its Base64 input");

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

    auto echoed = j;
    echoed.id = "0f12ab34cd56ef78";
    echoed.provider = "gemini";
    const auto wire = sf::remote_command(echoed);
    if (wire.find(echoed.id) != std::string::npos)
        throw std::runtime_error("Gemini command echo contains the full receipt ID");
    check(echoed, 0, exact, j.cwd);
    const auto fetch = sf::saved_receipt_command(echoed.id, 5);
    if (fetch.find(echoed.id) != std::string::npos)
        throw std::runtime_error("Gemini recovery echo contains the full receipt ID");
    sf::Proc reader;
    reader.args = {"/bin/sh", "-c", fetch};
    reader.timeout = 10;
    const auto saved = sf::execute(reader);
    if (saved.code || sf::import_receipt(echoed, saved.out).code != 0)
        throw std::runtime_error("Gemini wrapper did not save its receipt");
    if (sf::execute(reader).out != "stratopass-lost-" + echoed.id + "\n")
        throw std::runtime_error("Gemini recovery kept a receipt it had returned");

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
    if (sf::remote_command(j).size() >= sf::b64_encode(sf::python_source(j)).size())
        throw std::runtime_error("small script command still pays for outer Base64");
    check(j, 0, "-arg", "");

    // Use readable argv to exercise the fallback when most bytes need escaping.
    auto quoted = j;
    quoted.id = "quote-heavy";
    quoted.provider = "codex-agent";
    quoted.script.clear();
    quoted.argv = {"/bin/echo", std::string(512, '\'')};
    if (sf::remote_command(quoted).find(sf::b64_encode(sf::python_source(quoted))) == std::string::npos)
        throw std::runtime_error("quote-heavy command did not use the shorter encoding");
    check(quoted, 0, quoted.argv.back() + "\n", "");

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

    // A real exit 125 must survive with distinct dropped counts and padded binary tails.
    readable.id = "fedcba9876543210";
    readable.argv.clear();
    readable.script_body = std::make_shared<const std::string>(R"sh(printf 'skip\373\377x\n'
printf 'longer\000ERR' >&2
exit 125
)sh");
    for (int limit : {0, 4}) {
        readable.tail = limit;
        check(readable, 125, "skip\xfb\xffx\n", std::string("longer\0ERR", 10));
    }

    j.id = "large-script";
    sf::atomic_write(j.script, "#" + std::string(200000, 'x') + "\nprintf '%s' \"$1\"\n");
    j.argv = {"large argument"};
    check(j, 0, "large argument", "");

    auto python = j;
    python.python_script = true;
    python.script = (temp.path / "source with spaces").string();
    python.argv = {"-c", "", "two words", "東京", "$(touch expanded)", "--"};
    std::string python_out = "café\n";
    for (const auto& arg : python.argv) python_out += arg + '\0';
    const std::string program = R"py(
import os, sys
if os.read(0, 1):
    sys.exit(91)
sys.stdout.buffer.write("café\n".encode())
for arg in sys.argv[1:]:
    sys.stdout.buffer.write(os.fsencode(arg) + b'\0')
print(len(payload), file=sys.stderr)
sys.exit(23)
)py";
    python.id = "python-small";
    python.provider = "codex-agent";
    sf::atomic_write(python.script, "payload = 'x'" + program);
    check(python, 23, python_out, "1\n");

    python.id = "python-bom";
    sf::atomic_write(python.script, "\xef\xbb\xbfpayload = 'x'" + program);
    check(python, 23, python_out, "1\n");

    python.id = "python-large";
    python.provider = "gemini";
    python.script_body = std::make_shared<const std::string>(
        "payload = '" + std::string(200000, 'x') + "'" + program);
    check(python, 23, python_out, "200000\n");

    // Each 512-byte tail spans a full block and a different short final write.
    python.id = "python-tails";
    python.provider = "codex-agent";
    python.argv.clear();
    python.script_body = std::make_shared<const std::string>(R"py(
import sys
up = bytes(range(256)) * 256
down = up[::-1]
sys.stdout.buffer.write(up * 3)
sys.stderr.buffer.write(down * 4)
sys.stdout.buffer.write(up[:73])
sys.stderr.buffer.write(down[:211])
)py");
    std::string out, err;
    for (int i = 0; i < 3 * 65536 + 73; ++i) out += static_cast<char>(i % 256);
    for (int i = 0; i < 4 * 65536 + 211; ++i) err += static_cast<char>(255 - i % 256);
    for (int limit : {0, 512}) {
        python.tail = limit;
        check(python, 0, out, err);
    }

    // Fill both pipes before reading more than a pipe's capacity. Check every
    // input byte through the digest, even when only a short output tail survives.
    python.id = "stdin-duplex";
    python.stdin_body = std::make_shared<const std::string>(out + err + "\nPY\n$(touch expanded)\n");
    python.script_body = std::make_shared<const std::string>(*python.script_body +
        "import hashlib\nprint(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())\n");
    check(python, 0, out + sf::sha256(*python.stdin_body) + "\n", err);

    // Both outputs exceed pipe capacity before the child reads to EOF. The
    // repeating byte pattern compresses, so the cutoff must use decoded size.
    auto duplex = python;
    for (int n : {0, 1, 511, 512, 513}) {
        duplex.id = "stdin-" + std::to_string(n);
        duplex.stdin_body = std::make_shared<const std::string>(out.substr(0, n));
        check_stdin_at_spawn(duplex);
        auto capture = duplex;
        capture.provider = "ssh";
        capture.capture = true;
        check_stdin_at_spawn(capture);
        check(duplex, 0, out + sf::sha256(*duplex.stdin_body) + "\n", err);
    }

    auto input = j;
    input.script.clear();
    input.provider = "gemini";
    input.stdin_body = python.stdin_body;
    input.id = "stdin-early-close";
    input.argv = {"/bin/sh", "-c", "exec 0<&-; printf closed; exit 23"};
    check(input, 23, "closed", "");

    auto small_pipe = input;
    small_pipe.id = "stdin-small-close";
    small_pipe.provider = "codex-agent";
    small_pipe.stdin_body = std::make_shared<const std::string>(out.substr(0, 512));
    small_pipe.tail = 0;
    check(small_pipe, 23, "closed", "");

    // The child can need more input even after closing both output pipes.
    input.id = "stdin-only";
    input.argv = {"/bin/sh", "-c", "exec >/dev/null 2>&1; test \"$(wc -c)\" -eq \"$1\"",
                  "sh", std::to_string(input.stdin_body->size())};
    check(input, 0, "", "");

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
    input.id = "stdin-timeout";
    input.timeout = 1;
    input.tail = 0;
    input.argv = j.argv;
    check(input, 124, "closed", "");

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
    small_pipe.id = "stdin-small-timeout";
    small_pipe.timeout = 1;
    small_pipe.argv = j.argv;
    check(small_pipe, 124, "orphan", "", true);
    return 0;
} catch (const std::exception& e) {
    std::cerr << "packet test failed: " << e.what() << '\n';
    return 1;
}
