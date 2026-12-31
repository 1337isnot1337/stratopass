#include "sf.hpp"

#include <climits>

namespace sf {

Outcome run_colab_ssh(const Job& j, const Save& save) {
    constexpr auto allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-";
    if (j.workspace.empty() || j.workspace.find_first_of("._-") == 0 ||
        j.workspace.find_first_not_of(allowed) != std::string::npos)
        return {"blocked", {}, "Colab SSH requires an existing session name (-w SESSION)"};

    bool submitted = false;
    try {
        Proc p;
        p.cancel_file = j.dir / "cancel";
        if (fs::exists(p.cancel_file))
            return {"cancelled", 130, "Cancelled before Colab SSH submission"};

        // Only command mode resolves an existing session without auto-creation.
        // Multiple command words select exact argv. Stream code over the SSH
        // channel so user arguments and scripts never enter a shell command.
        p.args = {j.bin.empty() ? "colab" : j.bin, "ssh", "-s", j.workspace, "--",
                  "python3", "-I", "-B", "-"};
        p.input = python_source(j);
        p.timeout = j.timeout > INT_MAX - 60 ? INT_MAX : j.timeout + 60;
        p.limit = 4 * 1024 * 1024; // find_receipt input limit
        save({{"state", "submitting"}});
        submitted = true;
        const auto result = execute(p);
        if (!result.truncated) {
            if (auto receipt = find_receipt(result.out, j.id))
                return import_receipt(j, *receipt);
            if (result.code == 2 && result.out.empty() &&
                result.err.find("[colab] session '" + j.workspace + "' not found.") != std::string::npos)
                return {"blocked", {}, "No such Colab session. Check colab sessions"};
        }
    } catch (const std::exception&) {
        if (!submitted) return {"blocked", {}, "Could not prepare Colab SSH submission"};
    }
    return {"unknown", {}, "No verified Colab SSH result. Inspect the session before retrying"};
}

} // namespace sf
