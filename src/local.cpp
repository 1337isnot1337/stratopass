#include "sf.hpp"

#include <system_error>

namespace sf {

Outcome run_local(const Job& j, const Save& save) {
    if (j.provider != "local")
        return {"blocked", std::nullopt, "Local execution requires --provider local"};
    if (j.script.empty() && (j.argv.empty() || j.argv.front().empty()))
        return {"blocked", std::nullopt, "Missing local command"};

    Proc p;
    if (!j.script.empty()) {
#ifdef _WIN32
        // The Windows launcher takes UTF-8 arguments. Keep forward slashes for sh.exe.
        const auto path = fs::absolute(fs::path(std::u8string(j.script.begin(), j.script.end())));
        const auto bytes = j.python_script ? path.u8string() : path.generic_u8string();
        p.args = {j.python_script ? "python.exe" : "sh.exe", std::string(bytes.begin(), bytes.end())};
#else
        p.args = {j.python_script ? "python3" : "/bin/sh", fs::absolute(j.script).string()};
#endif
    }
    if (j.python_script) p.args.insert(p.args.begin() + 1, {"-X", "utf8"});
    p.args.insert(p.args.end(), j.argv.begin(), j.argv.end());
    p.cwd = j.cwd;
    p.environment = j.vars;
    p.timeout = j.timeout;
    p.cancel_file = j.dir / "cancel";
    p.out_file = j.dir / "stdout";
    p.err_file = j.dir / "stderr";
    p.limit = 0; // Only the full output files are needed.

    save({{"state", "running"}});
    // posix_spawn reports ENOENT for both a missing cwd and a missing program.
    std::error_code ec;
    if (!p.cwd.empty() && !fs::is_directory(p.cwd, ec) && !fs::exists(p.cancel_file)) {
        const std::string message = "Local working directory is unavailable";
        atomic_write(p.out_file, "");
        atomic_write(p.err_file, message + "\n");
        return {"failed", 126, message};
    }
    p.stdin_dir = j.dir;
    const Capture result = j.stdin_body ? execute(p, *j.stdin_body) : execute(p);
    if (result.cancelled) return {"cancelled", 130, "Local job cancelled"};
    if (result.timed_out) return {"failed", 124, "Local job timed out"};
    if (result.code != 0) return {"failed", result.code, "Local command failed"};
    return {"done", 0, {}};
}

} // namespace sf
