#include "sf.hpp"
#include "terminal.hpp"

#include <algorithm>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <iterator>
#include <optional>
#include <poll.h>
#include <set>
#include <string_view>
#ifdef __linux__
#include <sys/inotify.h>
#endif
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <thread>
#include <unistd.h>
#ifdef __APPLE__
#include <crt_externs.h>
#include <mach-o/dyld.h>
#endif
#include <utility>

namespace sf {
using namespace std::chrono_literals;
namespace {
using Clock = std::chrono::steady_clock;

struct PaneSize {
    size_t columns, rows, full_columns;
};

// Reserve 20 of the 80 rows for the UI and 16 columns for decorations.
size_t pane_columns(size_t cells) {
    return 16 + (cells + 59) / 60;
}

size_t redraw_cells(size_t command, size_t tail, std::string_view suffix = {}) {
    // The wrapper writes stdout, its counts and digest, then stderr. If the
    // count is visible, the suffix already contains the entire encoded stderr.
    // Use its length only to size the screen. We still need one complete reply.
    const auto stream = 4 * ((tail + 2) / 3);
    const auto count = suffix.find(",\"stdout_dropped\":");
    const auto err = count == suffix.npos ? stream : std::min(stream, suffix.size() - count);
    return command + 512 + stream + err;
}

size_t redraw_columns(size_t command, size_t tail, std::string_view suffix = {}) {
    const auto width = pane_columns(redraw_cells(command, tail, suffix));
    return std::clamp<size_t>((width + 127) / 128 * 128, 256, 4096);
}

PaneSize pane_size(size_t command, size_t tail, bool modern, bool cpu_limited) {
    const auto full = redraw_columns(command, tail);
    // Keep the widest view when even a full redraw may need scrollback.
    if (!modern || full == 4096) return {full, 80, full};

    // A smaller pane reduces the client's redraw work during long waits.
    // With a CPU limit, reserve 1 KiB per stream even for large jobs. The
    // original pane can still expand to fit the full reply after completion.
    const bool large = command > 4096 || full > 512;
    const auto limit = std::min<size_t>(tail, large && !cpu_limited ? 4096 : 1024);
    // Current clients usually show large pastes as a single line with the
    // exact length. Keep space for the reply and widen if the paste is clipped.
    const auto paste = command >= 16 * 1024 ? size_t{3072} : command;
    const auto cells = std::max(paste, 512 + 8 * ((limit + 2) / 3));
    const auto columns = std::max<size_t>(160, (pane_columns(cells) + 31) / 32 * 32);
    if (columns == full) return {full, 80, full};
    const auto usable = columns - 16;
    const auto rows = 20 + (cells + usable - 1) / usable;
    return {columns, std::max<size_t>(40, (rows + 3) / 4 * 4), full};
}

std::string conversation_id(std::string id) {
    // /resume in the TUI accepts prefixes. Batch jobs must pin the whole ID.
    if (id.size() != 36) return {};
    for (size_t i = 0; i < id.size(); ++i) {
        char &c = id[i];
        if (c >= 'A' && c <= 'F') c = static_cast<char>(c + ('a' - 'A'));
        const bool dash = i == 8 || i == 13 || i == 18 || i == 23;
        if (dash ? c != '-' : !((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return {};
    }
    return id;
}

// Keep the launcher directory stable for installations that require workspace
// trust. Neither job data nor the tmux socket belongs in this directory.
fs::path launcher(const Job &job) {
    fs::path dir = job.launcher_dir;
    if (!dir.empty()) {
        if (!dir.is_absolute()) throw std::runtime_error("Gemini launcher_dir must be absolute");
    } else if (auto override = std::getenv("STRATO_GEMINI_DIR"); override && *override) {
        dir = override;
        if (!dir.is_absolute()) throw std::runtime_error("STRATO_GEMINI_DIR must be absolute");
    } else {
        dir = fs::absolute(job.dir).parent_path().parent_path() / "gemini-workspace";
        if (::mkdir(dir.c_str(), 0700) && errno != EEXIST)
            throw std::runtime_error("Cannot create the Gemini launcher directory");
    }
    // A trailing slash or /. makes lstat follow a final symlink.
    while (dir.has_relative_path() && (!dir.has_filename() || dir.filename() == "."))
        dir = dir.parent_path();
    struct stat st{};
    if (::lstat(dir.c_str(), &st) || !S_ISDIR(st.st_mode) || st.st_uid != ::geteuid() ||
        (st.st_mode & 0077) || !fs::is_empty(dir))
        throw std::runtime_error("Gemini requires a private empty directory at " + dir.string());
    return dir;
}

Proc client(const fs::path &dir) {
    Proc p;
    p.cwd = dir;
    p.timeout = 8;
    p.environment = {
        {"TERM", "xterm-256color"}, {"AGY_CLI_DISABLE_AUTO_UPDATE", "true"}, {"PWD", dir.string()}};
    // Retain the CLI's own sign-in and keyring, never forward unrelated API
    // keys, shell startup overrides or a parent tmux server to the new session.
    static constexpr std::string_view keep[] = {"PATH",
                                                "HOME",
                                                "USER",
                                                "LOGNAME",
                                                "LANG",
                                                "LC_CTYPE",
                                                "LC_ALL",
                                                "XDG_CONFIG_HOME",
                                                "XDG_DATA_HOME",
                                                "XDG_STATE_HOME",
                                                "XDG_CACHE_HOME",
                                                "XDG_RUNTIME_DIR",
                                                "DBUS_SESSION_BUS_ADDRESS"};
#ifdef __APPLE__
    auto e = *::_NSGetEnviron();
#else
    auto e = environ;
#endif
    for (; e && *e; ++e) {
        std::string_view entry(*e);
        auto name = entry.substr(0, entry.find('='));
        if (std::find(std::begin(keep), std::end(keep), name) == std::end(keep))
            p.unset.emplace_back(name);
    }
    return p;
}

struct IdleTitle {
    std::string id;
    bool missing_id = false;
};

IdleTitle idle_conversation(const Terminal &terminal) {
    constexpr std::string_view prefix = "stratopass idle ";
    auto title = terminal.call({"display-message", "-p", "#{pane_title}"});
    title.resize(title.find_last_not_of(" \t\r\n") + 1);
    if (title.starts_with(prefix)) return {conversation_id(title.substr(prefix.size()))};
    title.erase(0, title.find_first_not_of(" \t\r\n"));
    return {{}, title == "stratopass idle"};
}

// Resolve our own executable before agy changes directories. Its title command
// runs through sh -c. Never look up another copy on the launcher's PATH.
fs::path title_executable() {
#ifdef __APPLE__
    uint32_t size = 0;
    ::_NSGetExecutablePath(nullptr, &size);
    std::string path(size, '\0');
    if (!size || ::_NSGetExecutablePath(path.data(), &size) != 0)
        throw std::runtime_error("Cannot locate StratoPass for Gemini");
    return fs::canonical(path.c_str());
#else
    const auto path = fs::read_symlink("/proc/self/exe");
    std::error_code ec;
    if (path.is_absolute() && fs::equivalent(path, "/proc/self/exe", ec)) return path;
    // An upgrade can unlink the executable while this job waits for a
    // slot. The callback runs in another process, so name our live worker.
    const auto worker = fs::path("/proc") / std::to_string(::getpid()) / "exe";
    if (!fs::equivalent(worker, "/proc/self/exe", ec))
        throw std::runtime_error("Cannot locate StratoPass for Gemini");
    return worker;
#endif
}

std::string client_settings(bool disable_animation, const fs::path &directory) {
    const auto command = "exec " + shell_quote(title_executable().string()) + " --gemini-title " +
                         shell_quote(directory.string());
    json settings = {{"title", {{"type", "command"}, {"enabled", true}, {"command", command}}}};
    if (disable_animation) settings["runningLightSpeed"] = "off";
    return settings.dump();
}

// The callback can see a finished command before the next two-second poll.
// Send only a wakeup in the private tmux directory. The pane is still the
// sole source of receipts, even when several updates arrive together.
bool title_address(std::string_view dir, sockaddr_un &address) {
    constexpr std::string_view prefix = "/tmp/stratopass-";
    if (!dir.starts_with(prefix) || dir.size() != prefix.size() + 6 ||
        dir.find('/', prefix.size()) != dir.npos)
        return false;
    address.sun_family = AF_UNIX;
#ifdef __APPLE__
    address.sun_len = sizeof(address);
#endif
    std::snprintf(address.sun_path, sizeof(address.sun_path), "%.*s/title", int(dir.size()), dir.data());
    return true;
}

void notify_title(std::string_view dir) {
    sockaddr_un address{};
    if (!title_address(dir, address)) return;
    const int fd = ::socket(AF_UNIX, SOCK_DGRAM, 0);
    if (fd < 0) return;
    ::sendto(fd, ".", 1, MSG_DONTWAIT, reinterpret_cast<sockaddr *>(&address), sizeof(address));
    ::close(fd);
}

class TitleUpdates {
    sockaddr_un address{};
    int fd = -1, cancel_fd = -1;
    fs::path cancel_file;

  public:
    explicit TitleUpdates(const fs::path &dir) {
        if (!title_address(dir.native(), address)) return;
        fd = ::socket(AF_UNIX, SOCK_DGRAM, 0);
        if (fd >= 0 && (::fcntl(fd, F_SETFD, FD_CLOEXEC) < 0 ||
                        ::bind(fd, reinterpret_cast<sockaddr *>(&address), sizeof(address)) < 0)) {
            ::close(fd);
            fd = -1;
        }
    }
    TitleUpdates(const TitleUpdates &) = delete;
    TitleUpdates &operator=(const TitleUpdates &) = delete;
    ~TitleUpdates() {
        if (cancel_fd >= 0) ::close(cancel_fd);
        if (fd >= 0) {
            ::close(fd);
            ::unlink(address.sun_path);
        }
    }

    // The CLI publishes the cancel flag by renaming it into the job directory.
    // A notification only shortens the wait. The flag itself remains authoritative.
    void watch_cancel([[maybe_unused]] const fs::path &flag) {
#ifdef __linux__
        cancel_file = flag;
        cancel_fd = ::inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
        constexpr auto mask = IN_ONLYDIR | IN_DONT_FOLLOW | IN_CREATE | IN_MOVED_TO;
        if (cancel_fd >= 0 && (cancel_fd <= STDERR_FILENO ||
                               ::inotify_add_watch(cancel_fd, flag.parent_path().c_str(), mask) < 0)) {
            ::close(cancel_fd);
            cancel_fd = -1;
        }
#endif
    }

    void wait_until(Clock::time_point until) const {
        using namespace std::chrono;
        const auto now = Clock::now();
        pollfd watch[] = {{until > now + 250ms ? fd : -1, POLLIN, 0}, {cancel_fd, POLLIN, 0}};
        while (watch[0].fd >= 0 || cancel_fd >= 0) {
            const auto ms = ceil<milliseconds>(until - Clock::now()).count();
            if (ms <= 0 || ::poll(watch, 2, static_cast<int>(ms)) <= 0) break;
            if (watch[0].revents & POLLIN) {
                // Allow a frame to paint. A stream of updates cannot force fast polling.
                until = std::min(until, std::max(now + 250ms, Clock::now() + 40ms));
                break;
            }
            if (!(watch[1].revents & POLLIN)) break;
            char events[4096];
            if (::read(cancel_fd, events, sizeof(events)) <= 0) break;
            if (fs::exists(cancel_file)) return;
            // An unrelated rename (for example, updated metadata) is not a reply.
        }
        std::this_thread::sleep_until(until);
        if (fd < 0) return;
        char byte;
        for (int i = 0; i < 16 && ::recv(fd, &byte, 1, MSG_DONTWAIT) > 0; ++i) {}
    }
};

// Ignore old shell activation hints in the transcript.
std::string_view footer(std::string_view text) {
    text = text.substr(0, text.find_last_not_of(" \t\r\n") + 1);
    size_t line = text.size();
    for (int i = 0; i < 5; ++i) {
        line = text.rfind('\n', line - 1);
        if (line == text.npos || line == 0) return text;
    }
    return text.substr(line + 1);
}

bool ready(std::string_view view, const fs::path &dir, bool bash, std::string_view paste, bool &compact) {
    if (view.find("Do you trust") != std::string::npos || view.find("Allow once") != std::string::npos ||
        view.find("Always allow") != std::string::npos)
        throw std::runtime_error("Review Gemini workspace trust or approval manually in " + dir.string());
    if (view.find("Conversation Not Opened") != std::string::npos ||
        view.find("is a local conversation") != std::string::npos ||
        view.find("send a message first") != std::string::npos ||
        view.find("Send a message first") != std::string::npos)
        throw std::runtime_error(
            "Gemini requires an existing remote conversation with a completed first message");
    if (view.find("Loading conversation") != view.npos) return false;
    const bool remote = view.find("remote workspace") != view.npos;
    auto status = footer(view);
    // agy 1.6.7 shows a bare ! instead of a mode banner on some terminals.
    // Match the input line, never an exclamation point inside chat text.
    auto line = status;
    for (int i = 0; i < 2; ++i) {
        auto newline = line.rfind('\n');
        if (newline == line.npos) {
            line = {};
            break;
        }
        line = line.substr(0, newline);
    }
    line.remove_prefix(line.rfind('\n') + 1);
    if (auto first = line.find_first_not_of(" \t"); first != line.npos) line.remove_prefix(first);
    line = line.substr(0, line.find_last_not_of(" \t\r") + 1);
    const bool prompt = line == "!" || line.starts_with("! ");
    const bool active = status.find("activated bash mode") != status.npos || (prompt && remote);
    if (!bash) return !active && remote;
    if (!active || (compact && !prompt)) return false;
    // A stale paste may still be visible above a new Bash or chat prompt.
    // Require a single unambiguous input row in either layout.
    std::string_view input;
    for (auto rest = status; !rest.empty();) {
        const auto cut = rest.find('\n');
        auto row = rest.substr(0, cut);
        row.remove_prefix(std::min(row.size(), row.find_first_not_of(" \t")));
        row = row.substr(0, row.find_last_not_of(" \t\r") + 1);
        if (row == ">" || row.starts_with("> ") || row.starts_with("❯")) return false;
        if (row == "!" || row.starts_with("! ")) {
            if (!input.empty()) return false;
            input = row;
        }
        if (cut == rest.npos) break;
        rest.remove_prefix(cut + 1);
    }
    if (paste.empty()) {
        if (!input.empty() && input != "!") return false;
        compact = prompt;
        return true;
    }
    if (!input.starts_with("! ")) return false;
    if (input.substr(2) == paste) return true;
    // The wrapper is printable ASCII, so bytes equal characters.
    constexpr std::string_view prefix = "! [Pasted text #";
    if (!input.starts_with(prefix)) return false;
    auto label = input.substr(prefix.size());
    auto end = label.find_first_not_of("0123456789");
    if (end == 0 || end == label.npos) return false;
    const auto expected = " " + std::to_string(paste.size()) + " chars]";
    return label.substr(end) == expected;
}

// -J joins tmux soft wraps. agy may still hard-wrap a JSON string with
// indentation, a border or a continuation marker. Strip only line edges,
// never arbitrary characters inside a value. import_receipt verifies both hashes.
std::string unwrap(std::string_view screen) {
    std::string text;
    text.reserve(screen.size());
    while (!screen.empty()) {
        auto nl = screen.find('\n');
        auto line = screen.substr(0, nl);
        line = line.substr(0, line.find_last_not_of(" \t\r") + 1);
        if (line.ends_with("│")) line.remove_suffix(3);
        line = line.substr(0, line.find_last_not_of(" \t\r") + 1);
        while (!line.empty()) {
            if (line.starts_with("│") || line.starts_with("⎿"))
                line.remove_prefix(3);
            else if (line.starts_with("\xc2\xa0"))
                line.remove_prefix(2);
            else if (line.front() == ' ' || line.front() == '\t')
                line.remove_prefix(1);
            else
                break;
        }
        text.append(line);
        if (nl == screen.npos) break;
        screen.remove_prefix(nl + 1);
    }
    return text;
}

// agy wraps long lines at spaces, which unwrap() drops. Returns where the
// text ending at `end` starts, or npos when it does not match.
size_t wrapped_start(std::string_view view, size_t end, std::string_view text) {
    while (!text.empty()) {
        if (text.back() == ' ') {
            text.remove_suffix(1);
        } else if (!end) {
            return view.npos;
        } else if (view[--end] != ' ') {
            if (view[end] != text.back()) return view.npos;
            text.remove_suffix(1);
        }
    }
    return end;
}

size_t last_wrapped(std::string_view view, std::string_view text) {
    for (auto end = view.rfind(text.back()); end != view.npos; end = view.rfind(text.back(), end - 1)) {
        if (const auto start = wrapped_start(view, end + 1, text); start != view.npos) return start;
        if (!end) break;
    }
    return view.npos;
}

constexpr std::string_view expand_hint = "ctrl+o to expand";

size_t expansion_count(std::string_view pane) {
    size_t count = 0;
    for (auto pos = pane.find(expand_hint); pos != pane.npos;
         pos = pane.find(expand_hint, pos + expand_hint.size()))
        ++count;
    return count;
}

// Gemini's packet ends with the stderr digest. A closing receipt without
// its opening brace can be the tail of a reply taller than the 80-row pane.
bool clipped_receipt(std::string_view view) {
    const auto end = view.find('}');
    return end != view.npos && view.find('{') > end && view.find("\"stderr_sha256\":\"") < end;
}

struct ReceiptConflict {};
struct SessionChanged {};

struct GeminiReceipts {
    const std::string &job_id;
    const std::string &marker;
    unsigned history_attempts_left = 2;
    std::string observed{};

    std::optional<std::string> read(const std::string &frame, size_t *offset = nullptr) const {
        auto receipt = find_receipt(frame, job_id, false, offset);
        if (receipt) {
            if (!observed.empty() && *receipt != observed)
                throw ReceiptConflict{};
        } else {
            // A partial or collapsed packet can grow. If a complete packet
            // was rejected in context, paging must not erase that ambiguity.
            // The isolated flat packet is only evidence for rejection.
            const auto start = frame.find(marker);
            const auto end = frame.find('}', start);
            if (end != frame.npos && find_receipt(frame.substr(start, end - start + 1), job_id))
                throw ReceiptConflict{};
        }
        return receipt;
    }
};

// A single empty read may be transient when the client exits. Share the
// allowance across the pane, its history and the surrounding title checks.
// Never repeat input or replace a read that already yielded bytes.
struct ReplyReads {
    const Terminal &terminal;
    const std::string &conversation;
    const Job &job;
    const Clock::time_point &until;
    bool retried = false;

    bool retry(const Terminal::CaptureError &error) {
        if (retried || !error.empty_read || Clock::now() >= until || fs::exists(job.dir / "cancel"))
            return false;
        retried = true;
        return true;
    }

    bool idle() {
        try {
            return idle_conversation(terminal).id == conversation;
        } catch (const Terminal::CaptureError &error) {
            if (!retry(error)) throw;
            return idle_conversation(terminal).id == conversation;
        }
    }

    std::string history() {
        const Args args{"capture-pane", "-p", "-J", "-S", "-768"};
        std::string frame;
        try {
            frame = terminal.call(args);
        } catch (const Terminal::CaptureError &error) {
            if (!retry(error)) throw;
            if (!idle()) throw SessionChanged{};
            frame = terminal.call(args);
        }
        if (!idle()) throw SessionChanged{};
        return unwrap(frame);
    }
};

std::optional<std::string> recover_receipt(ReplyReads &reads, GeminiReceipts &receipts,
                                           std::string_view visible, bool &pane_only) {
    // Capture history and the pane together. Never splice two snapshots or
    // import a receipt entirely in history, even if it has the expected ID.
    const auto history = reads.history();
    // Check the whole capture even when a redraw prevents import. Paging
    // may evict this claim before the next pane or history read.
    size_t start;
    auto receipt = receipts.read(history, &start);
    pane_only = !receipt && history == visible;
    if (!history.ends_with(visible)) {
        --receipts.history_attempts_left;
    } else {
        receipts.history_attempts_left = 0;
        const auto boundary = history.size() - visible.size();
        if (receipt && start < boundary && receipt->size() > boundary - start &&
            receipt->starts_with(receipts.marker))
            return receipt;
    }
    if (receipt) receipts.observed = std::move(*receipt);
    return std::nullopt;
}

// Read the pane and its liveness in one tmux invocation. The client can
// exit between polls, leaving the only copy of a reply in the original pane.
std::string reply_frame(const Terminal &terminal, bool &closed) {
    auto frame = terminal.call({"capture-pane", "-p", "-J", ";", "display-message", "-p",
                                "#{pane_dead}"});
    if (!frame.ends_with("\n0\n") && !frame.ends_with("\n1\n"))
        throw std::runtime_error("Missing private terminal state");
    closed = frame[frame.size() - 2] == '1';
    frame.resize(frame.size() - 2);
    return frame;
}

// Never mistake a local client signal for the remote program's exit status.
// Older tmux versions may return an empty field or lose the pane entirely.
json terminal_loss(const Terminal &original, bool has_frame) {
    if (!has_frame) return {{"terminal_loss", "server_missing"}};
    json loss = {{"terminal_loss", "client_exit"}};
    try {
        auto value = original.call({"display-message", "-p", "#{pane_dead_signal}"});
        if (value.ends_with('\n')) value.pop_back();
        unsigned signal = 0;
        const auto end = value.data() + value.size();
        const auto [ptr, ec] = std::from_chars(value.data(), end, signal);
        if (ec == std::errc{} && ptr == end && signal && signal < 128) {
            loss["terminal_signal"] = signal;
        } else {
            // tmux prints names on macOS and the BSDs.
            static constexpr std::pair<std::string_view, int> names[] = {
                {"hup", SIGHUP},   {"int", SIGINT},   {"quit", SIGQUIT}, {"ill", SIGILL},
                {"trap", SIGTRAP}, {"abrt", SIGABRT}, {"fpe", SIGFPE},   {"kill", SIGKILL},
                {"bus", SIGBUS},   {"segv", SIGSEGV}, {"sys", SIGSYS},   {"pipe", SIGPIPE},
                {"alrm", SIGALRM}, {"term", SIGTERM}, {"usr1", SIGUSR1}, {"usr2", SIGUSR2},
                {"xcpu", SIGXCPU}, {"xfsz", SIGXFSZ}};
            for (const auto &[name, number] : names)
                if (value == name) loss["terminal_signal"] = number;
        }
    } catch (const Terminal::CaptureError &) {
        // A missing diagnostic must not stop read-only recovery.
    }
    return loss;
}

// A lost tmux server can take the last visible frame with it. Open only the
// original UUID and inspect its visible reply. Never paste, press Enter,
// expand history or start a new conversation during this recovery.
std::optional<std::string> reopen_receipt(const Terminal &terminal, const Args &launch,
                                          const Job &job, const Save &save, const std::string &id,
                                          GeminiReceipts &receipts, Clock::time_point deadline) {
    auto until = std::min(deadline, Clock::now() + 30s);
    auto stopped = [&] { return Clock::now() >= until || fs::exists(job.dir / "cancel"); };
    if (stopped() || launcher(job) != terminal.directory()) return std::nullopt;
    terminal.call(launch);
    save({{"terminal_reopened", true}});
    auto delay = 100ms;
    bool awaiting_redraw = false;
    while (!stopped()) {
        const auto before = idle_conversation(terminal);
        // The terminal can render before agy installs its title callback.
        if (awaiting_redraw && before.id.empty()) throw SessionChanged{};
        if (!before.id.empty()) {
            if (before.id != id) throw SessionChanged{};
            const auto screen = terminal.screen();
            bool compact = false;
            if (ready(screen, terminal.directory(), false, {}, compact)) {
                if (idle_conversation(terminal).id != id) throw SessionChanged{};
                if (stopped()) return std::nullopt;
                const auto view = unwrap(screen);
                auto packet = receipts.read(view);
                // An idle prompt can precede the restored history. Only wait
                // for a redraw if there is no hint of a partial claim to lose.
                if (packet || view.find(job.id) != view.npos || view.find("\\u") != view.npos ||
                    clipped_receipt(view))
                    return packet;
                awaiting_redraw = true;
                until = std::min(until, Clock::now() + 2s);
            } else if (awaiting_redraw) return std::nullopt;
        }
        std::this_thread::sleep_until(std::min(until, Clock::now() + delay));
        delay = std::min(2 * delay, 500ms);
    }
    return std::nullopt;
}

// Current clients discard direct Bash output when they exit, but the remote
// program keeps running and saves its receipt on the VM. Reopen the original
// UUID and send one fixed command that only waits for and prints that receipt.
template <class Launch>
std::optional<std::string> fetch_receipt(const Terminal &terminal, const Launch &launch,
                                         const Job &job, const Save &save, const std::string &id,
                                         GeminiReceipts &receipts, Clock::time_point deadline,
                                         bool limited) {
    auto until = std::min(deadline, Clock::now() + 30s);
    auto stopped = [&] { return Clock::now() >= until || fs::exists(job.dir / "cancel"); };
    if (stopped() || launcher(job) != terminal.directory()) return std::nullopt;
    const auto left = std::chrono::duration_cast<std::chrono::seconds>(deadline - Clock::now()).count();
    const auto command = saved_receipt_command(job.id, static_cast<int>(left));
    const auto [initial, rows, full] = pane_size(command.size(), job.tail, true, limited);
    terminal.call(launch(initial, rows));
    save({{"terminal_reopened", true}});

    bool compact = false;
    size_t hints = 0;
    std::optional<std::string> shown;
    auto wait_ready = [&](bool bash, std::string_view paste, Clock::duration limit) {
        const auto end = std::min(until, Clock::now() + limit);
        for (auto delay = 100ms; Clock::now() < end && !stopped(); delay = std::min(2 * delay, 500ms)) {
            const auto screen = terminal.screen();
            bool next = compact;
            if (ready(screen, terminal.directory(), bash, paste, next)) {
                const auto active = idle_conversation(terminal).id;
                if (!active.empty() && active != id) throw SessionChanged{};
                if (!active.empty()) {
                    const auto view = unwrap(screen);
                    if (view.find(job.id) != view.npos) {
                        if (!bash) shown = receipts.read(view);
                        return false;
                    }
                    hints = std::max(hints, expansion_count(view));
                    compact = next;
                    return !stopped();
                }
            }
            std::this_thread::sleep_until(std::min(end, Clock::now() + delay));
        }
        return false;
    };
    if (!wait_ready(false, {}, 30s)) return shown;
    terminal.call({"send-keys", "-l", "!"});
    if (!wait_ready(true, {}, 5s)) return std::nullopt;
    terminal.call({"load-buffer", "-"}, command);
    terminal.call({"paste-buffer", "-p", "-d"});
    if (!wait_ready(true, command, 4s)) return std::nullopt;
    terminal.call({"send-keys", "Enter"});

    until = deadline + 30s;
    const auto lost = "stratopass-lost-" + job.id;
    std::string previous;
    bool expanded = false, widened = false, can_expand = false, rejected = false;
    std::optional<std::string> clipped;
    for (auto delay = 125ms; !stopped(); delay = std::min(delay * 2, 2000ms)) {
        std::this_thread::sleep_until(std::min(until, Clock::now() + delay));
        if (stopped()) break;
        auto screen = terminal.screen();
        if (screen != previous) {
            previous = std::move(screen);
            clipped.reset();
            shown.reset();
            auto view = unwrap(previous);
            if (view.find(lost) != view.npos) return std::nullopt;
            const auto pos = view.find(receipts.marker);
            if (pos != view.npos) {
                const auto before = std::string_view(view).substr(0, pos);
                if (before.find(job.id) == before.npos && before.find("\\u") == before.npos)
                    view.erase(0, pos);
                shown = receipts.read(view);
            }
            const auto failure = last_wrapped(view, "sending command to remote terminal: failed_precondition:");
            rejected = pos == view.npos && failure != view.npos &&
                       wrapped_start(view, failure, command) != view.npos;
            can_expand = pos == view.npos ? expansion_count(view) > hints
                                          : view.find(expand_hint) != view.npos;
            if (pos == view.npos && !widened && !can_expand && clipped_receipt(view))
                clipped.emplace(std::move(view));
        }
        if (!(shown || rejected || (can_expand && !expanded) || clipped)) continue;
        // The title can lag behind the reply.
        const auto active = idle_conversation(terminal).id;
        if (active.empty()) continue;
        if (active != id) throw SessionChanged{};
        if (shown) return shown;
        if (rejected) return std::nullopt;
        if (clipped) {
            const auto suffix = clipped->substr(0, clipped->find('}') + 1);
            const auto cells = redraw_cells(command.size(), job.tail, suffix);
            const size_t height = full == 4096 ? std::max<size_t>(80, 20 + (cells + 4079) / 4080) : 80;
            terminal.call({"resize-window", "-x", std::to_string(full), "-y", std::to_string(height)});
            widened = true;
            clipped.reset();
            until = std::min(until, Clock::now() + 15s);
        } else {
            terminal.call({"send-keys", "C-o"});
            expanded = true;
        }
        delay = 125ms;
    }
    return std::nullopt;
}
} // namespace

// agy supplies session JSON on stdin. Only a validated ID may reach the title.
std::string gemini_title(std::string_view state, std::string_view directory) {
    if (state.find('\0') != state.npos) return "busy";
    std::set<std::string> keys;
    auto validate = [&](int depth, json::parse_event_t event, json &value) {
        if (depth > 32 || (depth == 1 && event == json::parse_event_t::key &&
                           !keys.insert(value.get<std::string>()).second))
            throw std::invalid_argument("Ambiguous Gemini state");
        return true;
    };
    const auto data = json::parse(state, validate, false);
    const auto status = data.find("agent_state");
    if (status == data.end() || *status != "idle") return "busy";
    const auto pending = data.find("pending_input_count");
    if (pending != data.end() && (!pending->is_number_integer() || *pending != 0)) return "busy";
    const auto id = data.find("conversation_id");
    if (id == data.end() || id->is_null() || *id == "") return "idle";
    if (!id->is_string()) return "busy";
    auto canonical = conversation_id(id->get<std::string>());
    if (canonical.empty()) return "busy";
    notify_title(directory);
    return "idle " + canonical;
}

Outcome run_gemini(const Job &job, const Save &save) {
    // Once Enter is attempted, report only the stage. Exceptions may contain private data.
    const char *unconfirmed = nullptr;
    auto cancelled = [&] { return fs::exists(job.dir / "cancel"); };
    const Outcome stopped{"cancelled", 130, "Cancelled before Gemini submission"};
    const Outcome interrupted{"unknown", {}, gemini_wait_cancelled};
    try {
        if (cancelled()) return stopped;
        const auto agy = job.bin.empty() ? "agy" : job.bin;
        const bool fresh = job.workspace == "new";
        auto id = conversation_id(job.workspace);
        if (!fresh && id.empty())
            throw std::runtime_error("Set --workspace to a full Gemini remote conversation UUID or new");
        // tmux interprets a trailing semicolon as a command separator even
        // when new-session receives an argument vector directly.
        if (agy.ends_with(';') || agy.starts_with('-'))
            throw std::runtime_error("Invalid Gemini executable");
        const auto &command = job.prepared_command;
        if (command.empty() || std::any_of(command.begin(), command.end(),
                                           [](unsigned char c) { return c < 32 || c > 126; }))
            throw std::runtime_error("Gemini requires a single printable command");

        auto dir = launcher(job);
        auto p = client(dir);
        p.cancel_file = job.dir / "cancel";
        p.args = {agy, "--version"};
        auto version = execute(p);
        int major, minor, patch;
        char extra;
        // Before 1.6.4 shell mode could execute a collapsed paste's literal label.
        if (version.code || version.timed_out || version.cancelled || version.truncated ||
            std::sscanf(version.out.c_str(), "%5d.%5d.%5d %c", &major, &minor, &patch, &extra) != 3 ||
            major < 1 || (major == 1 && (minor < 6 || (minor == 6 && patch < 4))))
            throw std::runtime_error("Gemini remote Bash requires Antigravity CLI 1.6.4 or newer");

        // Two 1 MiB tails expand to about 2.8 MB in Base64. Match find_receipt's
        // byte cap as well as limiting the number of captured history rows.
        p.limit = 4 * 1024 * 1024;
        Terminal terminal(p);
        const bool modern = major > 1 || minor > 6 || patch >= 7;
        struct rlimit cpu{};
        const bool limited = ::getrlimit(RLIMIT_CPU, &cpu) == 0 && cpu.rlim_cur != RLIM_INFINITY;
        const auto [initial, rows, full] = pane_size(command.size(), job.tail, modern, limited);
        // Keep the job's notification address stable if the client is reopened.
        const auto settings = client_settings(modern, terminal.socket_directory());
        auto launch = [&](size_t columns, size_t height = 80) {
            Args args{
                "new-session",          "-d", "-x",         std::to_string(columns), "-y",
                std::to_string(height), agy,  "--settings", settings, "--remote-agent"};
            if (!fresh) args.insert(args.end(), {"--resume", id});
            return args;
        };
        terminal.call(launch(initial, rows));
        TitleUpdates updates(terminal.socket_directory());
        const auto marker = "{\"job\":\"" + job.id + "\"";
        size_t previous_hints = 0;
        std::string previous;
        bool compact = false;
        const bool narrow = command.size() > (initial - 16) * (rows - 20);
        bool widened = false;
        auto widen = [&] {
            terminal.call({"resize-window", "-x", std::to_string(full), "-y", "80"});
            widened = true;
        };
        auto wait_ready = [&](bool bash, auto duration, std::string_view paste = {}) {
            const auto start = Clock::now();
            const auto until = start + duration;
            auto delay = 50ms;
            bool matched = false, next_compact = compact;
            std::optional<Clock::time_point> missing_since;
            while (Clock::now() < until && !cancelled()) {
                // A toggle or paste must produce a new frame. The title can
                // change independently, so never cache its idle/UUID check.
                if (auto screen = terminal.screen(); screen != previous) {
                    previous = std::move(screen);
                    next_compact = compact;
                    matched = ready(previous, dir, bash, paste, next_compact);
                    // History can scroll off-screen before the session is idle.
                    const auto before = unwrap(previous);
                    if (before.find(marker) != before.npos)
                        throw std::runtime_error(
                            "Gemini already shows output for this job. Check the remote session");
                    previous_hints = std::max(previous_hints, expansion_count(before));
                }
                const auto [active, missing_id] = matched ? idle_conversation(terminal) : IdleTitle{};
                // A fresh remote workspace can be idle before agy assigns a UUID.
                if (fresh && !bash && missing_id) {
                    const auto now = Clock::now();
                    if (!missing_since)
                        missing_since = now;
                    else if (now - *missing_since > 2s)
                        throw std::runtime_error(
                            "Fresh Gemini session has no conversation UUID. Send a first message "
                            "manually in agy --remote-agent, then use -w <full UUID>");
                } else {
                    missing_since.reset();
                }
                if (!active.empty()) {
                    // Only a fresh remote workspace can supply its own ID.
                    // Once bound, never follow the terminal to a different session.
                    if (fresh && !bash && id.empty()) id = active;
                    if (active == id) {
                        compact = next_compact;
                        return true;
                    }
                    if (bash)
                        throw std::runtime_error("Gemini conversation changed before submission");
                }
                // A client that displays the full paste may have scrolled
                // the prompt off screen. Reveal it without pasting again.
                // The same command, session and original deadline still apply.
                if (!paste.empty() && !matched && narrow && !widened && Clock::now() - start >= 350ms) {
                    widen();
                    delay = 50ms;
                    continue;
                }
                // During startup an idle title can precede the next poll.
                // It only wakes the reader. The prompt and session must still match.
                const auto next = std::min(until, Clock::now() + delay);
                if (bash) std::this_thread::sleep_until(next);
                else updates.wait_until(next);
                delay = std::min(delay * 2, bash ? 300ms : 800ms);
            }
            return false;
        };
        if (!wait_ready(false, 55s))
            throw std::runtime_error("Check agy --remote-agent and workspace trust in " + dir.string());
        terminal.call({"send-keys", "-l", "!"});
        if (!wait_ready(true, 5s)) throw std::runtime_error("Gemini did not confirm remote Bash mode");

        // Keep the payload off the local process command line. No newline,
        // model prompt, approval key or local shell fallback.
        terminal.call({"load-buffer", "-"}, command);
        terminal.call({"paste-buffer", "-p", "-d"});
        if (!wait_ready(true, 4s, command))
            throw std::runtime_error("Could not verify the complete Gemini Bash paste");
        // Keep the last frame long enough to read it. If the worker also
        // dies, tmux itself discards the dead pane and its private server.
        // -C runs a fixed tmux command, and -q tolerates older notice formats.
        terminal.call({"set-hook", "-g", "pane-died", "run-shell -b -d 30 -C kill-server", ";",
                       "set-option", "-p", "remain-on-exit", "on", ";", "set-option", "-pq",
                       "remain-on-exit-format", ""});
        json submitting = {{"state", "submitting"}, {"remote_id", id}};
        if (limited) submitting["terminal_cpu_limit_s"] = cpu.rlim_cur;
        save(submitting);
        if (cancelled()) return stopped;
        unconfirmed = "Gemini terminal input was not confirmed";
        terminal.call({"send-keys", "Enter"});
        unconfirmed = "Gemini submission unconfirmed";
        save({{"state", "running"}});

        unconfirmed = "Could not capture Gemini terminal output";
        auto until = Clock::now() + std::chrono::seconds(job.timeout) + 45s;
        auto delay = 125ms;
        bool expanded = false, can_expand = false, partial = false, rejected = false;
        ReplyReads reads{terminal, id, job, until};
        GeminiReceipts receipts{job.id, marker};
        std::optional<std::string> clipped;
        std::string resized_suffix;
        const auto finish_receipt = [&](const std::string &packet, bool retained) {
            unconfirmed = "Could not verify or save Gemini receipt";
            auto outcome = import_receipt(job, packet);
            if (retained) save({{"terminal_frame_recovered", true}});
            return outcome;
        };
        updates.watch_cancel(p.cancel_file);
        while (Clock::now() < until && !cancelled()) {
            updates.wait_until(std::min(until, Clock::now() + delay));
            if (cancelled()) return interrupted;
            delay = std::min(delay * 2, 2000ms);
            bool closed = false;
            std::optional<std::string> screen;
            if (!resized_suffix.empty() && idle_conversation(terminal).id != id)
                throw SessionChanged{};
            try {
                screen = reply_frame(terminal, closed);
            } catch (const Terminal::CaptureError &error) {
                if (!reads.retry(error)) throw;
                try {
                    if (idle_conversation(terminal).id != id) throw SessionChanged{};
                } catch (const Terminal::CaptureError &title) {
                    // Two empty reads alone do not prove the server exited.
                    if (!title.empty_read || !terminal.server_gone(error, title)) throw;
                    closed = true;
                }
                if (!closed) {
                    screen = reply_frame(terminal, closed);
                    if (idle_conversation(terminal).id != id) throw SessionChanged{};
                }
            }
            if (screen && *screen != previous) {
                previous = std::move(*screen);
                clipped.reset();
                auto view = unwrap(previous);
                auto pos = view.find(marker);
                if (pos != view.npos) {
                    // Prior terminal output may contain unmatched braces. Skip it
                    // only if it cannot contain an earlier claim with a different
                    // key order, whitespace or a Unicode-escaped job ID.
                    const auto before = std::string_view(view).substr(0, pos);
                    if (before.find(job.id) == before.npos && before.find("\\u") == before.npos) {
                        view.erase(0, pos);
                        pos = 0;
                    }
                    if (auto receipt = receipts.read(view)) {
                        if (!resized_suffix.empty()) {
                            if (idle_conversation(terminal).id != id) throw SessionChanged{};
                            if (!receipt->ends_with(resized_suffix)) throw ReceiptConflict{};
                        }
                        return finish_receipt(*receipt, closed);
                    }
                    if (!partial) delay = 125ms;
                    partial = true;
                }
                // agy can reopen an idle conversation whose remote terminal
                // no longer accepts commands. Ignore errors in previous turns.
                constexpr std::string_view error =
                    "sending command to remote terminal: failed_precondition:";
                const auto failure = last_wrapped(view, error);
                const auto echoes = [&](std::string_view text) {
                    return failure != view.npos && wrapped_start(view, failure, text) != view.npos;
                };
                rejected = pos == view.npos && echoes(command);
                // A clipped echo only justifies a wider read. Require the
                // whole command next to the error before reporting rejection.
                if (initial < full && !widened && !closed && !partial && resized_suffix.empty() &&
                    receipts.observed.empty() && !rejected &&
                    echoes(std::string_view(command).substr(command.size() > 1024 ? command.size() - 1024 : 0)) &&
                    reads.idle()) {
                    widen();
                    delay = 125ms;
                    continue;
                }
                // A fully collapsed reply may hide its ID alongside older
                // collapsed replies. Require an additional hint in that case.
                can_expand = pos == view.npos ? expansion_count(view) > previous_hints
                                              : view.find(expand_hint, pos) != view.npos;
                // The title can become idle without a redraw. Keep the normalized
                // pane for that check, invalidating it on every changed frame.
                if (receipts.history_attempts_left && pos == view.npos && !rejected &&
                    !can_expand && clipped_receipt(view))
                    clipped.emplace(std::move(view));
            }
            // After resizing, read only the original pane. Never page,
            // reopen or send any input to obtain a different answer.
            if (!resized_suffix.empty()) {
                if (closed) break;
                continue;
            }
            // The final reply can cross the top of a retained pane. Read
            // the same pane with its history before giving up on a dead client.
            if (clipped && screen && (!closed || (!partial && !cancelled())) && reads.idle()) {
                bool pane_only = false;
                if (auto receipt = recover_receipt(reads, receipts, *clipped, pane_only))
                    return finish_receipt(*receipt, closed);
                if (closed) break;
                auto suffix = clipped->substr(0, clipped->find('}') + 1);
                const auto width = redraw_columns(command.size(), job.tail, suffix);
                // Beyond the widest pane, add rows.
                const auto cells = redraw_cells(command.size(), job.tail, suffix);
                const size_t height = width == 4096 ? std::max<size_t>(80, 20 + (cells + 4079) / 4080) : 80;
                if (pane_only && (initial < full || (modern && height > 80)) && !widened && !partial &&
                    receipts.observed.empty() &&
                    clipped->find(job.id) == clipped->npos && clipped->find("\\u") == clipped->npos &&
                    !cancelled() && Clock::now() < until) {
                    // The client kept no scrollback. Require the entire visible
                    // suffix in a single new packet, never join two captures.
                    resized_suffix = std::move(suffix);
                    terminal.call({"resize-window", "-x", std::to_string(width > initial ? width : full),
                                   "-y", std::to_string(height)});
                    save({{"terminal_resized", true}});
                    until = std::min(until, Clock::now() + (height > 80 ? 15s : 5s));
                    delay = 125ms;
                }
                clipped.reset();
            }
            if (closed) {
                // Never reopen an unbound launch or replace partial evidence.
                if (fresh || partial || rejected || can_expand || expanded || clipped ||
                    !receipts.observed.empty() || cancelled())
                    break;
                // Preserve the original client's exit even if launching recovery fails.
                save(terminal_loss(terminal, screen.has_value()));
                Terminal resumed(p);
                std::optional<std::string> packet;
                if (!modern) {
                    packet = reopen_receipt(resumed, launch(full), job, save, id, receipts, until);
                } else {
                    try {
                        packet = fetch_receipt(resumed, launch, job, save, id, receipts, until, limited);
                    } catch (const Terminal::Cancelled &) {
                        throw;
                    } catch (const std::exception &) {
                        // A failed recovery leaves the original loss to report.
                    }
                }
                if (!packet) break;
                return finish_receipt(*packet, false);
            }
            if (rejected && idle_conversation(terminal).id == id)
                return {"unknown", {},
                        "Gemini remote terminal failed a precondition. Check the original session "
                        "and workspace before retrying"};
            if (!expanded && can_expand && idle_conversation(terminal).id == id) {
                terminal.call({"send-keys", "C-o"});
                expanded = true;
                delay = 125ms;
            }
        }
        if (cancelled()) return interrupted;
        return {
            "unknown",
            {},
            "Gemini disconnected without a verified receipt. Check the remote session before retrying"};
    } catch (const Terminal::Cancelled &) {
        // Once Enter was attempted, stopping tmux cannot confirm the remote exit.
        return unconfirmed ? interrupted : stopped;
    } catch (const ReceiptConflict &) {
        return {"unknown", {}, "Conflicting Gemini receipts. Check the remote session before retrying"};
    } catch (const SessionChanged &) {
        return {"unknown", {}, "Gemini session changed or was busy during result recovery. "
                               "Check the remote session before retrying"};
    } catch (const Terminal::CaptureError &e) {
        if (unconfirmed)
            return {"unknown", {},
                    "Gemini terminal capture failed. Check the remote session before retrying"};
        std::error_code ec;
        if (fs::exists(job.dir / "cancel", ec)) return stopped;
        return {"blocked", {}, e.what()};
    } catch (const std::exception &e) {
        if (unconfirmed)
            return {"unknown", {}, std::string(unconfirmed) + ". Check the remote session before retrying"};
        std::error_code ec;
        if (fs::exists(job.dir / "cancel", ec)) return stopped;
        return {"blocked", {}, e.what()};
    }
}
} // namespace sf
