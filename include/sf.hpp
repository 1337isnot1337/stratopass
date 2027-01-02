#pragma once
#include <cstdint>
#include <filesystem>
#include <functional>
#include <iosfwd>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>
#include <stdexcept>
#include <nlohmann/json.hpp>
namespace sf {
namespace fs = std::filesystem;
using json = nlohmann::json;
using Args = std::vector<std::string>;
enum class LockMode { exclusive, inventory };
using Save = std::function<void(const json &)>;
using Script = std::shared_ptr<const std::string>;
// CloudSSH stops each raft exec after 600 seconds by default.
inline constexpr int raft_timeout = 540;
struct Job {
    std::string id, provider, workspace, bin, script, env, cwd, profile, account, account_revision, launcher_dir;
    bool capture = false;
    Args argv;
    int timeout = 900;
    int wait_slot = 0;
    int tail = 4096;
    fs::path dir;
    Script script_body; // A non-null snapshot can contain an empty script.
    bool python_script = false;
    Script stdin_body;
    size_t files = 0; // Number of explicit --file frames in stdin_body.
    std::string prepared_command; // Encoded before waiting for a provider slot.
    std::map<std::string, std::string> vars; // Environment variables for the program.
    std::string git_commit; // Abbreviated local HEAD when --check-git is set.
    size_t git_changes = 0;
};
struct Outcome {
    std::string state;
    std::optional<int> code;
    std::string message;
    // A verified receipt reports both counts, even when both are zero.
    struct Receipt {
        std::uint64_t out_dropped, err_dropped;
        std::string logs_sha256;
        std::string git_commit = {}; // Remote HEAD reported for --check-git.
    };
    std::optional<Receipt> receipt = std::nullopt;
};
struct Capture {
    int code = -1;
    std::string out, err;
    bool timed_out = false, cancelled = false, truncated = false, launch_failed = false;
    bool stdout_truncated = false, stderr_truncated = false;

    void set_truncation(bool out_cut, bool err_cut) {
        stdout_truncated = out_cut;
        stderr_truncated = err_cut;
        truncated = out_cut || err_cut;
    }
};
struct Proc {
    Args args;
    std::string input;
    int timeout = 30;
    size_t limit = 1048576;
    fs::path cwd, out_file, err_file, cancel_file;
    std::map<std::string, std::string> environment;
    std::vector<std::string> unset;
    // After input, request chunks until empty. Each input view remains valid
    // until the next call. Each sink consumes its stream up to its limit instead
    // of saving the prefix. Windows may run each callback on its own thread.
    std::function<std::string_view()> next_input;
    std::function<void(std::string_view)> stdout_sink, stderr_sink;
    // Override limit per stream. Zero drains without capturing. Spool files remain complete.
    std::optional<size_t> stdout_limit, stderr_limit;
    // Unix: stage stdin in an unlinked file here so programs can reopen /dev/stdin.
    fs::path stdin_dir;
    // Unix: seconds a cancelled or timed-out child gets after SIGTERM to clean up.
    int grace = 0;
    // Unix: connect all three streams to a private pseudo-terminal and send
    // no input. Its output arrives as stdout. Setting *stop ends the child early.
    bool terminal = false;
    const bool *stop = nullptr;
};
#ifdef _WIN32
// Allow padding outside quotes, preserving spaces in names and unquoted relative paths.
template <class Text> void unquote_windows_path_entry(Text &dir) {
    size_t first = 0, end = dir.size();
    while (first < end && (dir[first] == ' ' || dir[first] == '\t')) ++first;
    while (first < end && (dir[end - 1] == ' ' || dir[end - 1] == '\t')) --end;
    if (end - first >= 2 && dir[first] == '"' && dir[end - 1] == '"')
        dir = dir.substr(first + 1, end - first - 2);
}
// A version suffix such as pip3.12 is part of the name.
inline void add_exe_extension(fs::path &path) {
    const auto ext = path.extension().native();
    if (ext.empty() || (ext.size() > 1 && ext[1] >= L'0' && ext[1] <= L'9')) path += L".exe";
}
#endif
// Synchronous. The caller owns stdin bytes until the child and all I/O workers finish.
// Capture a bounded prefix per stream and optionally spool the full streams to files.
Capture execute(const Proc &p, std::string_view stdin_bytes);
inline Capture execute(const Proc &p) { return execute(p, p.input); }
#ifndef _WIN32
// Children run in their own process groups. While one of these is alive, the
// first SIGINT, SIGTERM or SIGHUP creates its cancel file instead of orphaning them.
struct CancelOnSignal {
    explicit CancelOnSignal(const fs::path &cancel_file);
    ~CancelOnSignal();
    CancelOnSignal(const CancelOnSignal &) = delete;
    CancelOnSignal &operator=(const CancelOnSignal &) = delete;
    int slot = -1;
};
bool interrupted();
#endif
// The limit applies only to bytes from the file. A prefix can reserve room for a wire header.
std::string read_file(const fs::path &p, size_t limit, std::string prefix = {});
std::string read_relative_file(const fs::path &p, size_t limit);
struct FileInput {
    Script body;
    size_t count;
};
FileInput file_input(const Args &paths, const Script &selection, size_t limit, bool validate_only,
                     const std::function<Script(const std::string &)> &load);
void file_command(Job &job);
void add_variable(Job &job, const std::string &spec);
void read_local_git(Job &job);
// Remove the remote HEAD trailer from stderr. Empty when the VM reported none.
std::string take_git_commit(std::string &err);
std::string take_git_commit(const fs::path &err_file);
inline constexpr size_t git_trailer_size = 29;
std::string git_warning(const Job &job, const std::string &remote);
void atomic_write(const fs::path &p, const std::string &data);
std::string shell_quote(const std::string &s); // single shell argument
std::string shell_join(const Args &args);
std::string sha256(std::string_view s); // lower hex
std::string sha256_base64(std::string_view s);
std::string b64_encode(const std::string &s);
std::string b64_decode(const std::string &s);
inline constexpr char gemini_wait_cancelled[] =
    "Gemini wait cancelled. The remote command may still be running. "
    "Check the original session before retrying.";
inline constexpr char terminal_size_error[] =
    "Encoded command must be under 128 KiB. Split the input or use SSH.";
inline constexpr char dock_size_error[] =
    "Encoded Dock command too large (112 KiB limit). Stage files separately";
inline constexpr char raft_size_error[] =
    "Encoded Raft command must be under 120 KiB. Split the input or use SSH.";
// CreateProcessW accepts under 32767 characters, including escaping and other arguments.
inline constexpr char windows_size_error[] =
    "Encoded command must be under 28 KiB on Windows. Split the input or use SSH.";
struct CommandLimit {
    size_t bytes;
    const char *message;
};
inline constexpr CommandLimit command_limit(std::string_view provider) {
#ifdef _WIN32
    if (provider == "dock" || provider == "raft") return {28 * 1024, windows_size_error};
#endif
    // Dock adds its supervisor and workspace checks to the same SSH argument.
    if (provider == "dock") return {112 * 1024, dock_size_error};
    // Raft wraps the command and its location options in one environment variable.
    if (provider == "raft") return {120 * 1024, raft_size_error};
    if (provider == "gemini") return {128 * 1024, terminal_size_error};
    return {0, nullptr};
}
// Serial planning retains the last input of each type. Execution workers
// copy only immutable references and build their own command for each job.
struct CommandPreview {
    struct Input {
        Script bytes, fast, compact;
    } script, input;
};
std::string remote_command(const Job &j, CommandPreview *preview = nullptr);
// Print the receipt a Gemini job saved on its VM, or stratopass-lost-ID.
std::string saved_receipt_command(const std::string &id, int seconds);
// SSH can send these as separate binary frames after the wrapper.
struct CaptureInputs {
    Script script, input;
};
std::string python_source(const Job &j, CaptureInputs *frames = nullptr);
std::string logs_digest(const std::string &id, int code, const std::string &out_hash,
                        const std::string &err_hash);
// Agent receipts use the compact or legacy two-digest schema.
std::string make_prompt(const Job &j);
Outcome
import_receipt(const Job &j,
               const std::string &response); // throw on malformed, write stdout stderr only if valid
// A whole response without a matching receipt returns nullopt. Verification and storage errors throw.
std::optional<Outcome> try_import_receipt(const Job &, std::string_view response);
// A successful match provides its original offset only for contiguous, undecorated input.
std::optional<std::string> find_receipt(const std::string &text, const std::string &id,
                                        bool allow_echo = false, size_t *offset = nullptr);
// Observe only a rendered snapshot or a completed, final-only stdout capture.
// No candidate and no rejection means the pane can still change. Only import_receipt
// verifies the candidate and writes logs.
enum class ClaudeFrame { pane, final_reply };
struct ClaudeObservation {
    std::optional<std::string> receipt;
    bool rejected = false;
};
ClaudeObservation observe_claude(const Capture &, const std::string &id, ClaudeFrame);
Outcome run_dock(const Job &, const Save &);
Outcome run_raft(const Job &, const Save &);
Args ssh_args(const Job &);
Outcome run_ssh(const Job &, const Save &);
Outcome run_colab(const Job &, const Save &);
Outcome run_codex(const Job &, const Save &);
Outcome run_claude(const Job &, const Save &);
Outcome run_grok(const Job &, const Save &);
#ifndef _WIN32
void clear_abandoned_claude(const fs::path &job_dir);
#endif
Outcome unconfirmed_claude(const std::string &id, const std::string &reason);
Outcome run_gemini(const Job &, const Save &);
#ifndef _WIN32
std::string gemini_title(std::string_view state, std::string_view directory);
#endif
Outcome run_local(const Job &, const Save &);
} // namespace sf

namespace sf {
Job load_profile(const std::string &name);
enum class BatchPass { validate, plan, execute };
using BatchRun = std::function<int(const Args&, BatchPass, json&, std::string&, Script)>;
int batch(const Args &args, const BatchRun &run);
using JobVisitor = std::function<void(json)>;
using ScanJobs = std::function<void(const JobVisitor &)>;
using JobFilter = std::function<bool(const json &)>;
using ScanMatchingJobs = void (*)(const JobFilter &, const JobVisitor &);
// Apply report filters before worker recovery. Only health defaults to a time window.
struct ReportOptions {
    enum class View { stats, health };
    ReportOptions(const Args &args, View view);
    bool operator()(const json &job) const;

    std::uint64_t now;
    unsigned seconds = 0;
    bool machine = false, brief = false, by_account = false, timings = false;

private:
    std::string_view account, provider;
};
int stats(ScanMatchingJobs scan, const Args &args);
int health(ScanMatchingJobs scan, const Args &args);
void write_brief(std::ostream &stream, const json &row, bool allow_omitted_exit = false);
std::string job_summary(const json &row);
using HistoryText = std::string (*)(const json &);
void write_history(const ScanJobs &scan, bool as_json, std::ostream &out, HistoryText render = job_summary);
// A projection runs only on rows entering the heap and must preserve created_ms and id.
json latest(const ScanJobs &scan, size_t limit, void (*project)(json &) = nullptr);
using LockedJobVisitor = std::function<void(const fs::path &, json)>;
using ScanLockedJobs = void (*)(const LockedJobVisitor &);
int prune(const Args &args, ScanLockedJobs scan, bool as_json);
fs::path accounts_path();
fs::path grok_key_path();
json read_accounts(const fs::path &path);
Job account_job(const std::string &name, const json &record);
void check_environment(const Job &job);
void check_account_name(const std::string &name);
bool fresh_quota_age(const json &age);
json quota_snapshot(const std::string &absolute_bin, const fs::path &cancel_file = {});
int transfer(const std::string &action, const Args &args);
} // namespace sf
namespace sf {
Outcome run_colab_ssh(const Job &, const Save &);
}
