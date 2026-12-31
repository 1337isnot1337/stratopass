#include "sf.hpp"

#include <string_view>
#include <utility>

namespace sf {
namespace {
constexpr size_t response_limit = 4 * 1024 * 1024;

std::string terminal_text(std::string_view input) {
    std::string text;
    text.reserve(input.size());
    while (!input.empty()) {
        if (!input.starts_with("\x1b[")) {
            text += input.front();
            input.remove_prefix(1);
            continue;
        }
        // CSI parameters, intermediates, then one final byte (possibly a brace).
        input.remove_prefix(2);
        while (!input.empty() && input.front() >= '0' && input.front() <= '?') input.remove_prefix(1);
        while (!input.empty() && input.front() >= ' ' && input.front() <= '/') input.remove_prefix(1);
        if (input.empty() || input.front() < '@' || input.front() > '~') return {};
        // Styling is transparent. Don't splice tokens across cursor operations.
        if (input.front() != 'm') text += '\n';
        input.remove_prefix(1);
    }
    return text;
}

std::string unbox(std::string_view text, size_t start, size_t end) {
    auto object = text.substr(start, end - start + 1);
    const auto left = text.substr(0, start).find_last_not_of(" \t");
    const auto right = text.find_first_not_of(" \t", end + 1);
    if (left == text.npos || right == text.npos) return std::string(object);
    for (std::string_view edge : {"│", "┃", "║", "|"}) {
        if (!text.substr(0, left + 1).ends_with(edge) || !text.substr(right).starts_with(edge))
            continue;
        // Join only paired borders within a framed receipt. Some terminal
        // captures have already removed the newline between adjacent rows.
        std::string joined;
        for (;;) {
            const auto cut = object.find(edge);
            if (cut == object.npos) break;
            auto row = object.substr(0, cut);
            while (row.ends_with(' ') || row.ends_with('\t')) row.remove_suffix(1);
            joined += row;
            object.remove_prefix(cut + edge.size());
            const auto next = object.find_first_not_of(" \t\r\n");
            if (next == object.npos || !object.substr(next).starts_with(edge)) return {};
            object.remove_prefix(next + edge.size());
            while (object.starts_with(' ') || object.starts_with('\t')) object.remove_prefix(1);
        }
        joined += object;
        return joined;
    }
    return std::string(object);
}

json parse_receipt(std::string_view input, const std::string& id, bool* claims_job = nullptr) {
    if (input.size() > response_limit || input.find('\0') != input.npos) return nullptr;

    // Observe every top-level job value before duplicate keys can overwrite it.
    // Stop building the DOM on a schema violation, but keep scanning for a late ID.
    struct Invalid {};
    size_t keys = 0;
    bool job_key = false, invalid = false;
    auto flat = [&](int depth, json::parse_event_t event, json& value) {
        using Event = json::parse_event_t;
        if (event == Event::array_start || (event == Event::object_start && depth != 0))
            invalid = true;
        if (depth == 1 && event == Event::key) {
            job_key = value == "job";
            if (++keys > 8) invalid = true;
        }
        if (depth == 1 && event == Event::value && job_key && claims_job && value == id)
            *claims_job = true;
        if (invalid && (!claims_job || depth > 32)) throw Invalid{};
        return !invalid;
    };
    json r;
    try {
        r = json::parse(input.begin(), input.end(), flat, false);
    } catch (const Invalid&) {
        return nullptr;
    }
    // Numeric overflow or invalid syntax can stop the parser before the ID.
    if (claims_job && r.is_discarded() && input.find(id) != input.npos) *claims_job = true;
    if (invalid || !r.is_object() || r.size() != 8 || !r.contains("job") || r.at("job") != id)
        return nullptr;
    for (const auto* field : {"stdout", "stderr", "stdout_sha256", "stderr_sha256"})
        if (!r.contains(field) || !r.at(field).is_string()) return nullptr;
    for (const auto* field : {"exit", "stdout_dropped", "stderr_dropped"})
        if (!r.contains(field) || !r.at(field).is_number_unsigned()) return nullptr;
    if (r.at("exit").get<std::uint64_t>() > 255) return nullptr;
    return r;
}

std::string decode_tail(const json& r, const std::string& name, size_t limit) {
    const auto& encoded = r.at(name).get_ref<const std::string&>();
    if (encoded.size() > 4 * ((limit + 2) / 3))
        throw std::runtime_error("Receipt stream exceeds tail limit");
    auto bytes = b64_decode(encoded);
    if (bytes.size() > limit || r.at(name + "_sha256") != sha256(bytes))
        throw std::runtime_error("Invalid receipt stream size or digest");
    return bytes;
}
} // namespace

std::optional<std::string> find_receipt(const std::string& input, const std::string& id, bool allow_echo) {
    if (input.size() > response_limit) return std::nullopt;
    const auto text = terminal_text(input);

    // A mismatched closer must never promote a nested object to top level.
    std::optional<std::string> match;
    std::string closers;
    size_t start = 0;
    bool quoted = false;
    for (size_t i = 0; i < text.size(); ++i) {
        const char c = text[i];
        if (quoted) {
            if (c == '\\') ++i;
            else if (c == '"') quoted = false;
        } else if (c == '"' && !closers.empty()) {
            quoted = true;
        } else if (c == '{' || c == '[') {
            if (closers.size() >= 32) return std::nullopt;
            if (closers.empty()) start = i;
            closers += c == '{' ? '}' : ']';
        } else if (c == '}' || c == ']') {
            if (closers.empty() || closers.back() != c) return std::nullopt;
            closers.pop_back();
            if (!closers.empty()) continue;
            if (text[start] != '{' || i - start < id.size()) continue;
            auto candidate = unbox(text, start, i);
            bool claims_job = false;
            if (parse_receipt(candidate, id, &claims_job).is_null()) {
                if (claims_job) return std::nullopt;
                continue;
            }
            // Claude can display both the tool output and an identical final reply.
            if (match) {
                if (!allow_echo || *match != candidate) return std::nullopt;
                allow_echo = false;
                continue;
            }
            match = std::move(candidate);
        }
    }
    if (!closers.empty()) return std::nullopt;
    return match;
}

Outcome import_receipt(const Job& j, const std::string& response) {
    const auto r = parse_receipt(response, j.id);
    if (r.is_null() || j.tail < 0) throw std::runtime_error("Invalid or mismatched receipt");
    const auto limit = static_cast<size_t>(j.tail);
    const auto out = decode_tail(r, "stdout", limit);
    const auto err = decode_tail(r, "stderr", limit);
    const int code = r.at("exit").get<int>();
    const json metadata = {{"stdout_dropped", r.at("stdout_dropped")},
                           {"stderr_dropped", r.at("stderr_dropped")}};
    try {
        atomic_write(j.dir / "stdout", out);
        atomic_write(j.dir / "stderr", err);
        atomic_write(j.dir / "receipt.json", metadata.dump() + "\n");
    } catch (const std::exception&) {
        throw std::runtime_error("Unable to store receipt files");
    }
    return {code == 0 ? "done" : "failed", code, {}};
}
} // namespace sf
