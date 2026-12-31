#include "sf.hpp"

#include <climits>
#include <cstdlib>
#include <sstream>
#include <unistd.h>

namespace sf {
namespace {
// A CLI exit code alone cannot tell us whether submission took place.
bool available(const std::string& bin) {
    if (bin.empty() || bin.find('\0') != std::string::npos) return false;
    auto executable = [](const fs::path& path) {
        std::error_code ec;
        return fs::is_regular_file(path, ec) && ::access(path.c_str(), X_OK) == 0;
    };
    if (bin.find('/') != std::string::npos) return executable(bin);
    const char* path = std::getenv("PATH");
    std::istringstream dirs(std::string(path ? path : "/bin:/usr/bin") + ':');
    for (std::string dir; std::getline(dirs, dir, ':');)
        if (executable(fs::path(dir) / bin)) return true;
    return false;
}
} // namespace

Outcome run_colab(const Job& j, const Save& save) {
    bool submitting = false;
    try {
        Proc p;
        p.cancel_file = j.dir / "cancel";
        if (fs::exists(p.cancel_file))
            return {"cancelled", 130, "Cancelled before Colab submission"};
        if (!available(j.bin)) return {"blocked", {}, "Colab CLI unavailable"};

        auto dir = fs::absolute(j.dir / ".colab-XXXXXX").string();
        if (!::mkdtemp(dir.data()))
            return {"blocked", {}, "Cannot create private Colab directory"};
        struct Cleanup {
            const std::string& dir;
            fs::path script;
            ~Cleanup() {
                ::unlink(script.c_str());
                ::rmdir(dir.c_str());
            }
        } temp{dir, {}};
        temp.script = fs::path(dir) / "job.py";
        atomic_write(temp.script, python_source(j));

        // CPU is the CLI default. The wrapper times the command, so allow VM startup too.
        p.args = {j.bin, "run", "--timeout", "0", temp.script.string()};
        p.timeout = j.timeout > INT_MAX - 120 ? INT_MAX : j.timeout + 120;
        p.limit = 4 * 1024 * 1024; // find_receipt input limit
        save({{"state", "submitting"}});
        submitting = true;
        const auto result = execute(p);
        if (result.truncated)
            return {"unknown", {}, "Colab output truncated. Check colab sessions before retrying"};
        if (auto receipt = find_receipt(result.out, j.id)) {
            auto outcome = import_receipt(j, *receipt);
            // Colab can report a failed VM release on stderr and still exit zero.
            if (result.cancelled || result.timed_out || result.code != 0 ||
                result.err.find("[colab] Failed to stop session") != std::string::npos)
                outcome.message = "Colab session cleanup unconfirmed. Check colab sessions";
            return outcome;
        }
        if (result.cancelled || result.timed_out)
            return {"unknown", {}, "Colab interrupted without a receipt. Check colab sessions"};
        return {"unknown", {}, "No Colab receipt. Check colab sessions before retrying"};
    } catch (const std::exception&) {
        if (!submitting)
            return {"blocked", {}, "Could not prepare Colab submission"};
        return {"unknown", {}, "Could not confirm Colab result. Check colab sessions before retrying"};
    }
}

} // namespace sf
