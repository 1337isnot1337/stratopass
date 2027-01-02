#include "sf.hpp"

#include <string_view>
#include <utility>
#include <zlib.h>

namespace sf {
namespace {
constexpr size_t response_limit = 4 * 1024 * 1024;

// Borrow undecorated input. Only allocate a buffer if a CSI needs stripping.
std::string_view terminal_text(std::string_view input, std::string& text, bool style_only = false) {
    auto csi = input.find("\x1b[");
    if (csi == input.npos) return input;
    text.reserve(input.size());
    while (csi != input.npos) {
        text += input.substr(0, csi);
        // CSI parameters, intermediates, then one final byte (possibly a brace).
        input.remove_prefix(csi + 2);
        while (!input.empty() && input.front() >= '0' && input.front() <= '?') input.remove_prefix(1);
        while (!input.empty() && input.front() >= ' ' && input.front() <= '/') input.remove_prefix(1);
        if (input.empty() || input.front() < '@' || input.front() > '~') return {};
        // Styling is transparent. Don't splice tokens across cursor operations.
        if (input.front() != 'm') {
            if (style_only) return {};
            text += '\n';
        }
        input.remove_prefix(1);
        csi = input.find("\x1b[");
    }
    text += input;
    return text;
}

std::string_view unbox(std::string_view text, size_t start, size_t end, std::string& joined) {
    auto object = text.substr(start, end - start + 1);
    const auto left = text.substr(0, start).find_last_not_of(" \t");
    const auto right = text.find_first_not_of(" \t", end + 1);
    if (left == text.npos || right == text.npos) return object;
    for (std::string_view edge : {"│", "┃", "║", "|"}) {
        if (!text.substr(0, left + 1).ends_with(edge) || !text.substr(right).starts_with(edge))
            continue;
        // Join only paired borders within a framed receipt. Some terminal
        // captures have already removed the newline between adjacent rows.
        auto cut = object.find(edge);
        if (cut == object.npos) return object;
        joined.reserve(object.size());
        while (cut != object.npos) {
            auto row = object.substr(0, cut);
            while (row.ends_with(' ') || row.ends_with('\t')) row.remove_suffix(1);
            joined += row;
            object.remove_prefix(cut + edge.size());
            const auto next = object.find_first_not_of(" \t\r\n");
            if (next == object.npos || !object.substr(next).starts_with(edge)) return {};
            object.remove_prefix(next + edge.size());
            while (object.starts_with(' ') || object.starts_with('\t')) object.remove_prefix(1);
            cut = object.find(edge);
        }
        joined += object;
        return joined;
    }
    return object;
}

// A numeric overflow can stop JSON parsing before the job field. Check only
// top-level string pairs in the already balanced object. Never import it.
bool mentions_job(std::string_view input, const std::string& id) {
    const auto equals = [](std::string_view token, std::string_view expected) {
        // One ASCII byte takes at most six bytes as a JSON escape.
        if (token.size() > 2 + 6 * expected.size()) return false;
        if (token.find('\\') == token.npos) return token.substr(1, token.size() - 2) == expected;
        const auto decoded = json::parse(token.begin(), token.end(), nullptr, false);
        const auto* value = decoded.get_ptr<const std::string*>();
        return value && *value == expected;
    };
    size_t depth = 0, value_at = input.npos;
    for (size_t i = 0; i < input.size(); ++i) {
        const auto c = input[i];
        if (c == '{' || c == '[') ++depth;
        else if (c == '}' || c == ']') --depth;
        else if (c == '"') {
            const size_t start = i;
            while (++i < input.size() && input[i] != '"')
                if (input[i] == '\\') ++i;
            if (i >= input.size()) return false;
            if (depth != 1) continue;
            const auto token = input.substr(start, i + 1 - start);
            if (start == value_at && equals(token, id)) return true;
            if (!equals(token, "job")) continue;
            const auto colon = input.find_first_not_of(" \t\r\n", i + 1);
            if (colon != input.npos && input[colon] == ':')
                value_at = input.find_first_not_of(" \t\r\n", colon + 1);
        }
    }
    return false;
}

json parse_receipt(std::string_view input, const std::string& id, bool* claims_job = nullptr) {
    if (input.empty() || input.size() > response_limit || input.find('\0') != input.npos) return nullptr;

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
            job_key = value.get_ref<const std::string&>() == "job";
            if (++keys > 8) invalid = true;
        }
        if (claims_job && depth == 1 && event == Event::value && value.is_string()) {
            auto& s = value.get_ref<std::string&>();
            if (job_key) {
                if (s == id) *claims_job = true;
            } else {
                // Discovery needs only the type. Import parses the original bytes.
                std::string{}.swap(s);
            }
        }
        if (invalid && (!claims_job || *claims_job || depth > 32)) throw Invalid{};
        return !invalid;
    };
    json r;
    try {
        r = json::parse(input.begin(), input.end(), flat, false);
    } catch (const Invalid&) {
        return nullptr;
    }
    if (claims_job && !*claims_job && r.is_discarded()) *claims_job = mentions_job(input, id);
    // The DOM keeps only the last value of each key. Matching its size to
    // the observed count also rejects duplicate keys in the shorter schema.
    if (invalid || !r.is_object() || keys != r.size() || (keys != 7 && keys != 8)) return nullptr;
    const auto job = r.find("job");
    if (job == r.end() || !job->is_string() || job->get_ref<const std::string&>() != id) return nullptr;
    const auto text = [&](const char* key) { return r.contains(key) && r.at(key).is_string(); };
    const auto number = [&](const char* key) { return r.contains(key) && r.at(key).is_number_unsigned(); };
    if (!number("exit")) return nullptr;
    if (keys == 7) {
        if (!text("o") || !text("e") || !text("h") || !number("od") || !number("ed"))
            return nullptr;
    } else if (text("stdout") == text("stdout_zlib") || text("stderr") == text("stderr_zlib") ||
               !text("stdout_sha256") || !text("stderr_sha256") ||
               !number("stdout_dropped") || !number("stderr_dropped")) {
        return nullptr;
    }
    if (r.at("exit").get<std::uint64_t>() > 255) return nullptr;
    return r;
}

void verify_compact(const Job& j, const json& r, size_t limit) {
    const auto& out = r.at("o").get_ref<const std::string&>();
    const auto& err = r.at("e").get_ref<const std::string&>();
    const auto& digest = r.at("h").get_ref<const std::string&>();
    const auto encoded_limit = 4 * ((limit + 2) / 3);
    if ((j.provider != "codex-agent" && j.provider != "claude" && j.provider != "grok") || digest.size() != 44 ||
        out.size() > encoded_limit || err.size() > encoded_limit)
        throw std::runtime_error("Invalid compact receipt");

    // Job IDs and canonical Base64 are single-line ASCII. Use fixed order
    // and unsigned decimal integers regardless of the incoming JSON layout.
    std::string fields;
    fields.reserve(j.id.size() + out.size() + err.size() + 48);
    fields.append(j.id).append("\n").append(std::to_string(r.at("exit").get<int>()));
    fields.append("\n").append(out).append("\n").append(std::to_string(r.at("od").get<std::uint64_t>()));
    fields.append("\n").append(err).append("\n").append(std::to_string(r.at("ed").get<std::uint64_t>()));
    if (sha256_base64(fields) != digest) throw std::runtime_error("Invalid compact receipt digest");
}

std::string inflate_tail(std::string& input, size_t limit) {
    // The job, never the received data, sets the allocation bound. Leave
    // one spare byte to distinguish an exact fit from an oversized stream.
    if (limit < 8192 || limit > 1024 * 1024 || input.size() > limit)
        throw std::runtime_error("Invalid compressed receipt size");
    std::string output(limit + 1, '\0');
    z_stream stream{};
    stream.next_in = reinterpret_cast<Bytef*>(input.data());
    stream.avail_in = static_cast<uInt>(input.size());
    stream.next_out = reinterpret_cast<Bytef*>(output.data());
    stream.avail_out = static_cast<uInt>(output.size());
    if (inflateInit(&stream) != Z_OK) throw std::runtime_error("Could not decode compressed receipt");
    const auto code = inflate(&stream, Z_FINISH);
    inflateEnd(&stream);
    if (code != Z_STREAM_END || stream.avail_in || stream.total_out > limit ||
        stream.total_out < 1024 || stream.total_out <= input.size() + 128)
        throw std::runtime_error("Invalid compressed receipt stream");
    output.resize(stream.total_out);
    return output;
}

std::string decode_tail(json& r, const std::string& name, size_t limit, bool compact) {
    // Release this Base64 buffer before decoding the next stream.
    const bool compressed = !compact && r.contains(name + "_zlib");
    auto encoded = std::move(r.at(compressed ? name + "_zlib" : name).get_ref<std::string&>());
    if (encoded.size() > 4 * ((limit + 2) / 3))
        throw std::runtime_error("Receipt stream exceeds tail limit");
    auto bytes = b64_decode(encoded);
    if (compressed) bytes = inflate_tail(bytes, limit);
    if (bytes.size() > limit || (!compact && r.at(name + "_sha256").get_ref<const std::string&>() != sha256(bytes)))
        throw std::runtime_error("Invalid receipt stream size or digest");
    return bytes;
}

// tmux supplies rendered text. Fold ASCII case and wrapped whitespace in
// bounded blocks so a large Base64 reply needs no second frame-sized copy.
bool claude_interaction(std::string_view screen) {
    std::string notice;
    notice.reserve(screen.size() < 4096 ? screen.size() : 4096);
    auto blocked = [&notice] {
        for (const auto* marker : {"attaching to an existing cloud session is not", "do you trust",
                                   "trust this folder", "trust the files", "please run /login",
                                   "sign in to claude", "not enabled for your account"})
            if (notice.find(marker) != std::string::npos) return true;
        return false;
    };
    for (char c : screen) {
        if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
            if (notice.empty() || notice.back() == ' ') continue;
            c = ' ';
        } else if (static_cast<unsigned char>(c) < 32 || c == 127) {
            return true; // Unexpected controls, including OSC and embedded NUL.
        } else if (c >= 'A' && c <= 'Z') {
            c += 'a' - 'A';
        }
        notice += c;
        if (notice.size() == 4096) {
            if (blocked()) return true;
            notice.erase(0, 4096 - 64); // Overlap exceeds the longest marker.
        }
    }
    return blocked();
}

std::optional<std::string> scan_receipts(std::string_view text, const std::string& id,
                                         bool allow_echo, size_t* offset, bool& conflict) {
    // A complete contradictory claim must not disappear on the next redraw.
    auto reject = [&conflict] {
        conflict = true;
        return std::nullopt;
    };

    // A mismatched closer must never promote a nested object to top level.
    std::optional<std::string> match;
    std::string closers;
    size_t start = 0, position = text.npos;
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
            std::string joined;
            const auto candidate = unbox(text, start, i, joined);
            // Only a JSON escape could hide an otherwise absent job ID.
            if (candidate.find(id) == candidate.npos && candidate.find('\\') == candidate.npos) continue;
            // An exact Claude echo already passed structural validation.
            if (match && *match == candidate) {
                if (!allow_echo) return reject();
                allow_echo = false;
                continue;
            }
            bool claims_job = false;
            if (parse_receipt(candidate, id, &claims_job).is_null()) {
                if (claims_job) return reject();
                continue;
            }
            if (match) return reject();
            if (offset && joined.empty()) position = start;
            if (joined.empty()) match.emplace(candidate);
            else match = std::move(joined);
        }
    }
    if (!closers.empty()) return std::nullopt;
    if (offset) *offset = position;
    return match;
}

} // namespace

std::optional<std::string> find_receipt(const std::string& input, const std::string& id,
                                        bool allow_echo, size_t* offset) {
    if (offset) *offset = input.npos;
    if (input.size() > response_limit) return std::nullopt;
    std::string cleaned;
    const auto text = terminal_text(input, cleaned);
    bool conflict = false;
    return scan_receipts(text, id, allow_echo, text.data() == input.data() ? offset : nullptr, conflict);
}

ClaudeObservation observe_claude(const Capture& frame, const std::string& id, ClaudeFrame source) {
    // Never splice pipes, trust a prefix or accept an interaction on stderr.
    if (frame.code || frame.cancelled || frame.timed_out || frame.truncated || frame.launch_failed ||
        !frame.err.empty() || frame.out.size() > response_limit)
        return {{}, true};
    if (source == ClaudeFrame::final_reply) {
        // A closed, final-only channel must contain one whole compact object.
        // No prose, tool echoes, screen decorations or legacy stream-only hashes.
        if (!parse_receipt(frame.out, id).contains("h")) return {{}, true};
        return {frame.out, false};
    }

    std::string cleaned;
    const auto text = terminal_text(frame.out, cleaned, true);
    if (!text.data() || claude_interaction(text)) return {{}, true};
    ClaudeObservation result;
    result.receipt = scan_receipts(text, id, true, nullptr, result.rejected);
    return result;
}

std::string logs_digest(const std::string& id, int code, const std::string& out_hash,
                        const std::string& err_hash) {
    return sha256(id + "\n" + std::to_string(code) + "\n" + out_hash + "\n" + err_hash);
}

Outcome import_receipt(const Job& j, const std::string& response) {
    if (auto outcome = try_import_receipt(j, response)) return std::move(*outcome);
    throw std::runtime_error("Invalid or mismatched receipt");
}

std::optional<Outcome> try_import_receipt(const Job& j, std::string_view response) {
    auto r = parse_receipt(response, j.id);
    if (r.is_null() || j.tail < 0) return std::nullopt;
    const auto limit = static_cast<size_t>(j.tail);
    const bool compact = r.contains("h");
    if (compact) verify_compact(j, r, limit);
    if (!j.capture && j.provider != "gemini" && (r.contains("stdout_zlib") || r.contains("stderr_zlib")))
        throw std::runtime_error("Unexpected compressed receipt");
    const auto out = decode_tail(r, compact ? "o" : "stdout", limit, compact);
    auto err = decode_tail(r, compact ? "e" : "stderr", limit, compact);
    const int code = r.at("exit").get<int>();
    const auto out_dropped = r.at(compact ? "od" : "stdout_dropped").get<std::uint64_t>();
    const auto err_dropped = r.at(compact ? "ed" : "stderr_dropped").get<std::uint64_t>();
    if ((out_dropped > 0 && out.size() != limit) || (err_dropped > 0 && err.size() != limit))
        throw std::runtime_error("Receipt reports dropped bytes without a full tail");
    Outcome::Receipt receipt{out_dropped, err_dropped, {}};
    if (!j.git_commit.empty()) receipt.git_commit = take_git_commit(err);
    if (!out_dropped && !err_dropped) {
        // Full receipts already verified the hashes of the decoded bytes.
        const auto out_hash = compact ? sha256(out) : r.at("stdout_sha256").get<std::string>();
        const auto err_hash = compact || !j.git_commit.empty() ? sha256(err)
                                                               : r.at("stderr_sha256").get<std::string>();
        receipt.logs_sha256 = logs_digest(j.id, code, out_hash, err_hash);
    }
    try {
        atomic_write(j.dir / "stdout", out);
        atomic_write(j.dir / "stderr", err);
    } catch (const std::exception&) {
        throw std::runtime_error("Unable to store receipt files");
    }
    return Outcome{code == 0 ? "done" : "failed", code, {}, std::move(receipt)};
}
} // namespace sf
