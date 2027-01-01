// Offline Claude and Git doubles. One isolated case uses real Git for Windows.
#include "sf.hpp"

#include <fstream>
#include <windows.h>

namespace fs = std::filesystem;
using sf::Args;
using namespace std::string_literals;

std::wstring env(const wchar_t* name) {
    const auto size = GetEnvironmentVariableW(name, nullptr, 0);
    if (!size) return {};
    std::wstring value(size, L'\0');
    if (GetEnvironmentVariableW(name, value.data(), size) != size - 1)
        throw std::runtime_error("invalid fixture environment");
    value.pop_back();
    return value;
}

bool redirected() {
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE), err = GetStdHandle(STD_ERROR_HANDLE);
    if (GetFileType(input) != FILE_TYPE_PIPE || GetFileType(out) != FILE_TYPE_PIPE ||
        GetFileType(err) != FILE_TYPE_PIPE || out == err) return false;
    // The launcher closes the writer. A key, a console or a different read error fails.
    char byte;
    DWORD count = 0;
    return !ReadFile(input, &byte, 1, &count, nullptr) && GetLastError() == ERROR_BROKEN_PIPE;
}

void emit(std::string_view data, DWORD stream = STD_OUTPUT_HANDLE) {
    DWORD written = 0;
    if (!WriteFile(GetStdHandle(stream), data.data(), static_cast<DWORD>(data.size()), &written, nullptr) ||
        written != data.size()) throw std::runtime_error("fixture pipe write failed");
}

sf::json packet(const std::string& job, int code, bool large = false) {
    const auto out = sf::b64_encode("out\0\xff\n"s + std::string(large ? 16384 : 0, 'x'));
    const auto err = sf::b64_encode("err\0\x1a\r\n"s);
    const auto hash = sf::sha256_base64(job + "\n" + std::to_string(code) + "\n" + out + "\n0\n" + err + "\n0");
    return {{"job", job}, {"exit", code}, {"o", out}, {"od", 0}, {"e", err}, {"ed", 0}, {"h", hash}};
}

int main(int argc, char** argv) try {
    std::wstring image(32768, L'\0');
    const auto size = GetModuleFileNameW(nullptr, image.data(), static_cast<DWORD>(image.size()));
    if (!size || size >= image.size()) return 90;
    image.resize(size);
    const fs::path exe(image), root = exe.parent_path().parent_path();
    const fs::path dir = env(L"HOME");
    if (dir.parent_path() != root) return 90;
    const auto mode = dir.filename().string();
    std::ofstream trace(dir / "trace", std::ios::app);
    trace << "call " << std::flush; // Even an unexpected invocation must be observable.
    const auto cwd = fs::current_path();
    if (cwd.filename() != L"claude-work" ||
        !fs::equivalent(cwd.parent_path().parent_path(), dir / L"job state 雪" / "jobs") ||
        !redirected()) return 91;
    if (env(L"PWD") != cwd.native() || env(L"GIT_CEILING_DIRECTORIES") != cwd.parent_path().native() ||
        env(L"GIT_CONFIG_GLOBAL") != L"NUL" || env(L"GIT_CONFIG_NOSYSTEM") != L"1") return 92;
    for (const auto* key : {L"GIT_DIR", L"GIT_WORK_TREE", L"GIT_INDEX_FILE", L"GIT_CONFIG_COUNT",
                            L"ANTHROPIC_API_KEY", L"ANTHROPIC_AUTH_TOKEN", L"ANTHROPIC_BASE_URL",
                            L"CLAUDE_CODE_REMOTE", L"OLDPWD"})
        if (GetEnvironmentVariableW(key, nullptr, 0)) return 92;

    const Args args(argv + 1, argv + argc);
    const fs::path wrapper = "stratopass_job.py";
    if (exe == root / L"tools 雪" / "git.exe") {
        if (args == Args{"init", "-q", "--template=", "--initial-branch=main"} &&
            fs::is_empty(cwd) && fs::create_directory(".git")) trace << "init\n";
        else if (args == Args{"add", "--force", "--", "stratopass_job.py"} &&
                 fs::is_regular_file(wrapper)) trace << "add\n";
        else if (args == Args{"-c", "user.name=StratoPass", "-c", "user.email=job@localhost",
                              "-c", "maintenance.auto=false", "-c", "core.logAllRefUpdates=false",
                              "commit", "-q", "-m", "Run StratoPass job"}) trace << "commit\n";
        else return 93;
        return 0;
    }
    if (exe != root / L"private bin 雪" / L"offline Claude 雪.EXE" || !fs::is_directory(".git")) return 94;
    if (args == Args{"auth", "status", "--json"} && !fs::exists(wrapper)) {
        trace << "auth\n";
        emit(sf::json{{"loggedIn", mode != "signed-out"}, {"authMethod", "claude.ai"}}.dump());
        return 0;
    }

    // Read the generated wrapper without executing the user's program.
    const auto source = sf::read_file(wrapper, 65536);
    const auto marker = "r=dict(job=\""s;
    const auto start = source.find(marker);
    if (start == source.npos || source.find("CLAUDE_CODE_REMOTE") == source.npos) return 95;
    const auto job = source.substr(start + marker.size(), 16);
    if (job != cwd.parent_path().filename().string()) return 95;
    const auto meta = sf::json::parse(sf::read_file(cwd.parent_path() / "meta.json", 65536));
    const auto session = mode == "failure" ? "session_01ABCDEFGHIJKLMNOPQRSTUV"s : "cse_0123456789abcdef"s;
    if (args == Args{"--safe-mode", "--effort", "low", "--cloud",
                     "Run `python3 -I -B stratopass_job.py` once in the cloud VM. "
                     "Return only its exact JSON output."} && meta.at("state") == "submitting") {
        trace << "submit\n";
        if (mode == "short-id") {
            // Preserve the actual commit before the provider removes its disposable workspace.
            fs::copy(cwd, cwd.parent_path() / L"snapshot", fs::copy_options::recursive);
            emit("Session ID: session_ABCDEFGH\r\n");
        } else if (mode == "malformed") {
            emit("https://claude.ai/code/" + session + "/extra\r\n");
        } else {
            emit("https://claude.ai/code/" + session + "?untrusted-query\r\n");
            if (mode == "two-ids") emit("Session ID: session_0123456789abcdef\r\n", STD_ERROR_HANDLE);
        }
        return mode == "submit-error" ? 7 : 0;
    }
    if (meta.at("state") != "running" || meta.at("remote_id") != session) return 96;
    if (args == Args{"--help"}) {
        trace << "help\n";
        emit("--safe-mode  Safe mode\r\n--ax-screen-reader  Screen reader\r\n");
        if (mode == "legacy") emit("--cloud [description]  Submit a task\r\n");
        else emit("--cloud [description|session_id|url]  Create a session or attach to an\r\n"
                  "  existing one by session ID or URL\r\n");
        if (mode == "mixed-help") emit("  -c, --cloud [description]  Submit a task\r\n");
        return 0;
    }
    if (args != Args{"--safe-mode", "--ax-screen-reader", "--cloud", session}) return 97;
    auto row = packet(job, mode == "success" ? 0 : 23, mode == "success");
    if (mode == "wrong-job") row = packet((job[0] == '0' ? "1" : "0") + job.substr(1), 23);
    if (mode == "corrupt") row["exit"] = 0; // Leave the original checksum intact.
    auto text = row.dump();
    if (mode == "conflict") text += "\n" + packet(job, 0).dump();
    if (mode == "partial") text.pop_back();
    if (mode == "conflict" || mode == "corrupt") std::ofstream(dir / "sent") << text;
    // Even a prompt written after the complete reply must prevent automatic import.
    emit(text + "\r\n");
    if (mode == "trust") emit("Do you trust this folder?\r\n", STD_ERROR_HANDLE);
    trace << "attach\n";
    return mode == "attach-error" ? 9 : 0;
} catch (...) {
    return 99;
}
