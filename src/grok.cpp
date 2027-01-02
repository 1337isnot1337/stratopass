#include "metrics.hpp"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cstdlib>
#include <iterator>
#include <string_view>
#include <thread>
#include <utility>
#ifndef _WIN32
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace sf {
namespace {
using namespace std::chrono_literals;
using Clock = std::chrono::steady_clock;

constexpr auto api = "https://api.cursor.com/v1/agents";
constexpr auto id_chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-";
constexpr size_t reply_limit = 8 * 1024 * 1024; // A 4 MiB receipt plus JSON escaping.
constexpr auto no_receipt = "No verified Grok receipt. Check the original agent before retrying";

const json &field(const json &object, const char *key) {
    static const json missing = nullptr;
    const auto it = object.find(key);
    return it == object.end() ? missing : *it;
}

std::string text(const json &object, const char *key) {
    const auto *value = field(object, key).get_ptr<const std::string *>();
    return value ? *value : std::string{};
}

bool valid_id(const std::string &id) {
    return !id.empty() && id.size() <= 128 && id.find_first_of("._-") != 0 &&
           id.find_first_not_of(id_chars) == id.npos;
}

// Returns an empty key when none is configured. Throws for an unsafe key file.
std::string api_key() {
    std::string key;
    if (const char *value = std::getenv("CURSOR_API_KEY"); value && *value) {
        key = value;
    } else {
        const auto path = grok_key_path();
        std::error_code ec;
        if (!path.has_parent_path() || fs::symlink_status(path, ec).type() == fs::file_type::not_found)
            return {};
#ifndef _WIN32
        struct stat info{};
        if (::lstat(path.c_str(), &info) || !S_ISREG(info.st_mode) || info.st_uid != ::geteuid() ||
            (info.st_mode & 077))
            throw std::runtime_error("unsafe key file");
#endif
        key = read_file(path, 4096);
    }
    const auto last = key.find_last_not_of(" \t\r\n");
    key.erase(last == key.npos ? 0 : last + 1);
    key.erase(0, key.find_first_not_of(" \t\r\n"));
    if (key.empty()) throw std::runtime_error("empty key");
    // The key travels inside a quoted curl config line.
    for (unsigned char c : key)
        if (c <= ' ' || c >= 127 || c == '"' || c == '\\') throw std::runtime_error("invalid key");
    return key;
}

// A fixed agent ID lets a lost create response be reconciled without a second POST.
std::string agent_id(const std::string &job) {
    auto h = sha256("stratopass-grok:" + job).substr(0, 32);
    h[12] = '4';
    h[16] = '8';
    return "bc-" + h.substr(0, 8) + "-" + h.substr(8, 4) + "-" + h.substr(12, 4) + "-" +
           h.substr(16, 4) + "-" + h.substr(20);
}

std::string agent_url(const json &agent, const std::string &id) {
    auto url = text(agent, "url");
    for (std::string_view origin : {"https://cursor.com/", "https://grok.com/"}) {
        if (url.starts_with(origin) && url.ends_with("/" + id) && url.size() <= 256 &&
            url.find_first_not_of(std::string(id_chars) + "/", origin.size()) == url.npos)
            return url;
    }
    return "https://cursor.com/agents/" + id;
}

struct Reply {
    int status = 0; // Zero when no complete HTTP response arrived.
    int retry_after = 0;
    bool unsent = false, cancelled = false;
    std::string body;
    json doc;

    bool ok() const { return status >= 200 && status < 300; }
    bool transient() const { return status == 0 || status == 408 || status == 429 || status >= 500; }
};

int leading_number(std::string_view s) {
    int n = 0;
    while (s.starts_with(' ')) s.remove_prefix(1);
    std::from_chars(s.data(), s.data() + s.size(), n);
    return n;
}

void parse_reply(std::string_view wire, Reply &reply) {
    // Skip interim 1xx blocks and any proxy handshake.
    while (wire.starts_with("HTTP/")) {
        const auto end = wire.find("\r\n\r\n");
        if (end == wire.npos) return;
        auto head = wire.substr(0, end + 2);
        wire.remove_prefix(end + 4);
        const auto space = head.find(' ');
        if (space == head.npos) return;
        reply.status = leading_number(head.substr(space));
        reply.retry_after = 0;
        for (auto eol = head.find("\r\n"); eol != head.npos; eol = head.find("\r\n")) {
            auto line = head.substr(0, eol);
            head.remove_prefix(eol + 2);
            std::string name(line.substr(0, 12));
            for (auto &c : name)
                if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
            if (name == "retry-after:") reply.retry_after = leading_number(line.substr(12));
        }
    }
    reply.body = wire;
}

struct Client {
    std::string bin, key;
    fs::path dir;

    Reply call(const std::string &path, bool post = false, const std::string &body = {},
               bool cancellable = false, int timeout = 30, const char *base = api) const {
        Proc p;
        p.args = {bin, "-q", "--silent", "--globoff", "--proto", "=https", "--include",
                  "--suppress-connect-headers", "--connect-timeout", "15", "--max-time",
                  std::to_string(timeout), "--config", "-"};
        p.input = "header = \"Authorization: Bearer " + key + "\"\n";
        p.unset = {"CURSOR_API_KEY", "SSLKEYLOGFILE"};
        p.timeout = timeout + 5;
        p.stdout_limit = reply_limit;
        p.stderr_limit = 0;
        if (cancellable) p.cancel_file = dir / "cancel";
        // curl before 8.2 limits config lines to 100 KiB. The staged body reuses
        // the private script file, which job completion also removes.
        struct Staged {
            fs::path path;
            ~Staged() {
                std::error_code ignored;
                if (!path.empty()) fs::remove(path, ignored);
            }
        } staged;
        if (post) {
            p.args.insert(p.args.end(), {"--request", "POST"});
            if (body.empty()) {
                p.args.insert(p.args.end(), {"--header", "Content-Length: 0"});
            } else {
                try {
                    staged.path = fs::absolute(dir / "script");
                    atomic_write(staged.path, body);
                } catch (const std::exception &) {
                    Reply reply;
                    reply.unsent = true;
                    return reply;
                }
                const auto file = staged.path.u8string();
                p.args.insert(p.args.end(), {"--header", "Content-Type: application/json",
                                             "--header", "Expect:", "--data-binary",
                                             "@" + std::string(file.begin(), file.end())});
            }
        } else if (path.ends_with("/stream")) {
            p.args.insert(p.args.end(), {"--header", "Accept: text/event-stream"});
        }
        p.args.push_back(base + path);

        Reply reply;
        const auto c = execute(p);
        reply.cancelled = c.cancelled;
        // curl could not start, resolve, connect, read the body or complete the TLS handshake.
        static constexpr int before_send[] = {2, 5, 6, 7, 26, 35, 60, 77};
        reply.unsent = c.launch_failed ||
                       (!c.timed_out && !c.cancelled &&
                        std::find(std::begin(before_send), std::end(before_send), c.code) != std::end(before_send));
        if (c.code != 0 || c.timed_out || c.cancelled || c.truncated) return reply;
        parse_reply(c.out, reply);
        if (!path.ends_with("/stream")) reply.doc = json::parse(reply.body, nullptr, false);
        return reply;
    }
};

// Only fixed text reaches job metadata. Provider messages can echo the prompt.
std::string rejection(const Reply &r) {
    const auto code = text(field(r.doc, "error"), "code");
    if (code == "plan_required") return "This Grok plan does not include cloud agents";
    if (code == "repository_required")
        return "Grok requires a repository for this account. Pass --env with an https repository URL";
    if (code == "repository_access" || code == "integration_not_connected")
        return "Grok cannot access that repository. Check the source control connection";
    if (code == "environment_not_found") return "Grok environment not found";
    if (code == "invalid_model") return "Grok rejected the model. Check STRATO_GROK_MODEL";
    if (code == "usage_limit_exceeded" || r.status == 402) return "Grok usage limit reached";
    if (r.status == 401) return "Grok rejected the API key";
    if (r.status == 403) return "The Grok API key is not allowed to run cloud agents";
    if (r.status == 413) return "Prompt too large for Grok. Split the input";
    if (r.status == 429) return "Grok rate limit reached";
    return "Grok rejected the request (HTTP " + std::to_string(r.status) +
           "). Check --env, the input size and the concurrent agent limit";
}

bool rejected(int status) {
    return status == 400 || status == 401 || status == 402 || status == 403 || status == 404 ||
           status == 413 || status == 422 || status == 429;
}

bool active_run(const std::string &s) {
    return s == "CREATING" || s == "RUNNING" || s == "WAITING_FOR_BACKGROUND_WORK";
}

bool ended_run(const std::string &s) {
    return s == "FINISHED" || s == "ERROR" || s == "CANCELLED" || s == "EXPIRED";
}

std::optional<Outcome> import_answer(const Job &j, const std::string &answer) {
    try {
        if (auto outcome = try_import_receipt(j, answer)) return outcome;
        if (auto receipt = find_receipt(answer, j.id)) return import_receipt(j, *receipt);
    } catch (const std::exception &) {
        // A mistyped receipt can still be recovered from the tool output.
    }
    return std::nullopt;
}

// Tool result shapes vary, so search every string inside them.
void collect_strings(const json &value, const std::string &id, std::vector<std::string> &found,
                     bool &conflict) {
    if (value.is_structured()) {
        for (const auto &child : value) collect_strings(child, id, found, conflict);
        return;
    }
    const auto *s = value.get_ptr<const std::string *>();
    if (!s || s->find(id) == s->npos) return;
    // Inspect each line so unrelated brackets in terminal output cannot hide the receipt.
    std::string_view rest = *s;
    while (!rest.empty()) {
        const auto eol = rest.find('\n');
        const auto line = rest.substr(0, eol);
        rest.remove_prefix(eol == rest.npos ? rest.size() : eol + 1);
        if (line.find(id) == line.npos) continue;
        const auto open = line.find("{\"job\"");
        if (open == line.npos) continue;
        const auto close = line.find('}', open);
        if (close == line.npos) continue;
        auto candidate = find_receipt(std::string(line.substr(open, close - open + 1)), id);
        if (!candidate) continue;
        if (found.empty()) found.push_back(std::move(*candidate));
        else if (found.front() != *candidate) conflict = true;
    }
}

std::optional<Outcome> import_stream(const Job &j, std::string_view stream) {
    std::vector<std::string> found;
    bool conflict = false, tool = false;
    while (!stream.empty()) {
        const auto eol = stream.find('\n');
        auto line = stream.substr(0, eol);
        stream.remove_prefix(eol == stream.npos ? stream.size() : eol + 1);
        if (line.ends_with('\r')) line.remove_suffix(1);
        if (line.empty()) {
            tool = false;
        } else if (line.starts_with("event:")) {
            line.remove_prefix(6);
            if (line.starts_with(' ')) line.remove_prefix(1);
            tool = line == "tool_call";
        } else if (tool && line.starts_with("data:") && line.find(j.id) != line.npos) {
            const auto event = json::parse(line.substr(5), nullptr, false);
            if (text(event, "status") == "completed")
                collect_strings(field(event, "result"), j.id, found, conflict);
        }
    }
    if (found.empty() || conflict) return std::nullopt;
    try {
        return import_receipt(j, found.front());
    } catch (const std::exception &) {
        return std::nullopt;
    }
}

void save_usage(const Client &client, const std::string &agent, const std::string &run,
                const Save &save) {
    try {
        const auto r = client.call("/" + agent + "/usage?runId=" + run, false, {}, false, 10);
        if (!r.ok()) return;
        const auto &usage = field(r.doc, "totalUsage");
        const auto input = metrics::number(field(usage, "inputTokens"));
        const auto output = metrics::number(field(usage, "outputTokens"));
        const auto read = metrics::number(field(usage, "cacheReadTokens"));
        const auto write = metrics::number(field(usage, "cacheWriteTokens"));
        const auto total = metrics::number(field(usage, "totalTokens"));
        if (!input || !output || !read || !write || !total || !*total) return;
        constexpr std::uint64_t bound = 1ULL << 50;
        if (*input > bound || *read > bound || *write > bound) return;
        // Match the Codex convention, where input includes cached tokens.
        save({{"usage", {{"input_tokens", *input + *read + *write},
                         {"cached_input_tokens", *read},
                         {"cache_write_input_tokens", *write},
                         {"output_tokens", *output},
                         {"total_tokens", *total}}}});
    } catch (const std::exception &) {
        // Usage is optional and in early access.
    }
}

Outcome watch(const Job &j, const Client &client, const std::string &agent, json run,
              const Save &save) {
    const auto id = text(run, "id");
    const auto path = "/" + agent + "/runs/" + id;
    const auto cancel = j.dir / "cancel";
    const auto archive = [&] {
        // An idle agent otherwise holds a concurrency slot for about ten minutes.
        try {
            client.call("/" + agent + "/archive", true, {}, false, 10);
        } catch (const std::exception &) {
        }
    };
    // Allow for VM startup and delivery beyond the program's own deadline.
    auto deadline = Clock::now() + std::chrono::seconds(j.timeout) + 180s;
    auto delay = 500ms;
    bool stopping = false, expired = false, unstopped = false;
    auto status = text(run, "status");
    const auto stop = [&] {
        const auto r = client.call(path + "/cancel", true, {}, false, 15);
        // A run that has not started yet can also refuse cancellation.
        unstopped = r.transient() || (r.status == 409 && status == "CREATING");
        return r;
    };
    int failures = 0;
    // The create response carries no result, so always read a finished run.
    bool fresh = false;

    while (!(fresh && ended_run(status))) {
        if (!stopping && (fs::exists(cancel) || Clock::now() >= deadline)) {
            stopping = true;
            expired = !fs::exists(cancel);
            deadline = Clock::now() + (stop().transient() ? 60s : 20s);
            delay = 500ms;
        } else if (stopping && Clock::now() >= deadline) {
            break;
        } else {
            const auto until = std::min(deadline, Clock::now() + delay);
            for (auto now = Clock::now(); now < until && (stopping || !fs::exists(cancel)); now = Clock::now())
                std::this_thread::sleep_for(std::min<Clock::duration>(100ms, until - now));
            if (!stopping && fs::exists(cancel)) continue;
            if (unstopped && !stop().transient()) deadline = std::max(deadline, Clock::now() + 20s);
        }
        auto r = client.call(path, false, {}, !stopping);
        if (r.cancelled) continue;
        const auto next = text(r.doc, "status");
        if (r.ok() && text(r.doc, "id") == id && text(r.doc, "agentId") == agent &&
            (active_run(next) || ended_run(next))) {
            failures = 0;
            fresh = true;
            status = next;
            run = std::move(r.doc);
            delay = std::min<std::chrono::milliseconds>(delay * 3 / 2, 5000ms);
            continue;
        }
        // Outages and rate limits can outlast any fixed number of retries. The deadline bounds them.
        if (r.ok() || r.status == 401 || r.status == 403 || (!r.transient() && ++failures > 12)) break;
        delay = r.status == 429
                    ? std::chrono::milliseconds(std::clamp(r.retry_after, 5, stopping ? 10 : 3600) * 1000)
                    : std::min<std::chrono::milliseconds>(std::max(delay * 2, 1000ms), 15000ms);
    }

    if (!(fresh && ended_run(status))) {
        if (!stopping || unstopped) client.call(path + "/cancel", true, {}, false, 15);
        return {"unknown", {}, "Lost track of the Grok run. Check the original agent before retrying"};
    }

    std::optional<Outcome> outcome;
    if (status == "FINISHED") outcome = import_answer(j, text(run, "result"));
    if (!outcome && (status == "FINISHED" || status == "ERROR")) {
        const auto stream = client.call(path + "/stream", false, {}, false, 20);
        if (stream.ok()) outcome = import_stream(j, stream.body);
    }
    if (outcome) save_usage(client, agent, id, save);
    archive();
    if (outcome) return std::move(*outcome);
    if (status == "FINISHED") return {"unknown", {}, no_receipt};
    if (status == "CANCELLED" && stopping && !expired)
        return {"cancelled", 130, "Grok cancelled the run. The program may have started"};
    if (expired) return {"unknown", {}, "Grok run exceeded its deadline and was stopped"};
    return {"unknown", {}, "Grok run ended with " + status + ". Check the original agent before retrying"};
}
// Accepts ID or ID,PARAM=VALUE,... and returns null for malformed input.
json parse_model(std::string_view spec) {
    const auto take = [&] {
        const auto comma = spec.find(',');
        std::string part(spec.substr(0, comma));
        spec.remove_prefix(comma == spec.npos ? spec.size() : comma + 1);
        return part;
    };
    if (spec.ends_with(',')) return nullptr;
    json model = {{"id", take()}};
    if (!valid_id(text(model, "id"))) return nullptr;
    while (!spec.empty()) {
        const auto part = take();
        const auto eq = part.find('=');
        if (eq == part.npos || !valid_id(part.substr(0, eq)) || !valid_id(part.substr(eq + 1))) return nullptr;
        model["params"].push_back({{"id", part.substr(0, eq)}, {"value", part.substr(eq + 1)}});
    }
    return model;
}

// Without parameters the API picks the default variant, which often enables the costlier Fast mode.
void disable_fast(const json &catalog, json &model) {
    const auto id = text(model, "id");
    const auto &items = field(catalog, "items");
    if (!items.is_array()) return;
    for (const auto &item : items) {
        const auto &aliases = field(item, "aliases");
        if (text(item, "id") != id &&
            !(aliases.is_array() && std::find(aliases.begin(), aliases.end(), json(id)) != aliases.end()))
            continue;
        const auto &variants = field(item, "variants");
        if (!variants.is_array()) return;
        for (const auto &variant : variants) {
            if (field(variant, "isDefault") != true || !field(variant, "params").is_array()) continue;
            auto wanted = field(variant, "params");
            bool fast = false;
            for (auto &param : wanted) {
                if (text(param, "id") == "fast" && text(param, "value") == "true") {
                    param["value"] = "false";
                    fast = true;
                }
            }
            if (!fast) return;
            for (const auto &other : variants) {
                if (field(other, "params") == wanted) {
                    model["params"] = std::move(wanted);
                    return;
                }
            }
            return;
        }
        return;
    }
}
} // namespace

Outcome run_grok(const Job &j, const Save &save) {
    if (j.provider != "grok") return {"blocked", {}, "Grok execution requires explicit provider selection"};
    bool submitted = false;
    try {
        const auto cancel = j.dir / "cancel";
        const Outcome stopped{"cancelled", 130, "Cancelled before Grok submission"};
        if (fs::exists(cancel)) return stopped;
        if (!j.env.empty()) check_environment(j);

        Client client{j.bin.empty() ? "curl" : j.bin, {}, j.dir};
        try {
            client.key = api_key();
        } catch (const std::exception &) {
            return {"blocked", {}, "Unusable Grok API key. Keep grok-api-key a private file (mode 600) holding only the key"};
        }
        if (client.key.empty())
            return {"blocked", {}, "No Grok API key. Set CURSOR_API_KEY or save the key in grok-api-key beside config.json"};

        // Omitting the model would use the account default, which may bill prepaid credit.
        json model = {{"id", "composer-2.5"}, {"params", {{{"id", "fast"}, {"value", "false"}}}}};
        if (const char *chosen = std::getenv("STRATO_GROK_MODEL"); chosen && *chosen) {
            auto custom = parse_model(chosen);
            if (custom.is_null()) return {"blocked", {}, "Invalid STRATO_GROK_MODEL"};
            if (custom != json{{"id", "composer-2.5"}}) {
                model = std::move(custom);
                if (!model.contains("params")) {
                    const auto catalog = client.call("", false, {}, true, 30, "https://api.cursor.com/v1/models");
                    if (catalog.cancelled) return stopped;
                    if (catalog.unsent) return {"blocked", {}, "Could not reach the Grok API"};
                    if (catalog.transient())
                        return {"blocked", {}, "Could not read the Grok model list. Retry, or give STRATO_GROK_MODEL explicit parameters"};
                    if (catalog.ok()) disable_fast(catalog.doc, model);
                }
            }
        }

        const auto agent = agent_id(j.id);
        json request = {{"agentId", agent},
                        {"name", "StratoPass " + j.id},
                        {"model", std::move(model)},
                        {"prompt", {{"text", make_prompt(j)}}}};
        if (j.env.starts_with("https://")) {
            request["repos"] = {{{"url", j.env}}};
            request["autoCreatePR"] = false;
        } else if (!j.env.empty()) {
            request["env"] = {{"type", "cloud"}, {"name", j.env}};
        }
        const auto body = request.dump();
        if (fs::exists(cancel)) return stopped;

        save({{"state", "submitting"}, {"remote_id", agent}});
        submitted = true;
        // Never interrupt the create call. Its response identifies the run to cancel.
        auto created = client.call("", true, body, false, 90);
        if (created.unsent) {
            save({{"remote_id", nullptr}});
            return {"blocked", {}, "Could not reach the Grok API"};
        }
        if (rejected(created.status)) {
            save({{"remote_id", nullptr}});
            return {"blocked", {}, rejection(created)};
        }

        json info, run;
        if (created.ok()) {
            info = field(created.doc, "agent");
            run = field(created.doc, "run");
        }
        const auto confirmed = [&] {
            return text(info, "id") == agent && text(run, "agentId") == agent && valid_id(text(run, "id"));
        };
        if (!confirmed()) {
            // The agent may exist even though the acknowledgement was lost.
            auto found = client.call("/" + agent);
            for (auto wait = 1s; found.transient() && wait <= 16s; wait *= 2) {
                std::this_thread::sleep_for(std::max(wait, std::chrono::seconds(std::min(found.retry_after, 15))));
                found = client.call("/" + agent);
            }
            info = found.ok() ? found.doc : json();
            run = {{"id", text(info, "latestRunId")}, {"agentId", agent}};
            if (!confirmed()) {
                save({{"url", agent_url(info, agent)}});
                return {"unknown", {}, "Grok submission unconfirmed. Check the original agent before retrying"};
            }
        }
        save({{"state", "running"}, {"url", agent_url(info, agent)}});
        return watch(j, client, agent, std::move(run), save);
    } catch (const std::exception &) {
        if (!submitted) return {"blocked", {}, "Could not prepare Grok submission"};
        return {"unknown", {}, "Could not verify Grok response. Check the original agent before retrying"};
    }
}
} // namespace sf
