#include "sf.hpp"

#include <climits>
#include <string_view>
#include <openssl/evp.h>

namespace sf {

std::string sha256(const std::string& s) {
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int length = 0;
    if (EVP_Digest(s.data(), s.size(), digest, &length, EVP_sha256(), nullptr) != 1 ||
        length != 32)
        throw std::runtime_error("SHA-256 failed");

    constexpr char hex[] = "0123456789abcdef";
    std::string out(2 * length, '\0');
    for (size_t i = 0; i < length; ++i) {
        out[2 * i] = hex[digest[i] >> 4];
        out[2 * i + 1] = hex[digest[i] & 15];
    }
    return out;
}

std::string b64_encode(const std::string& s) {
    if (s.empty()) return {};
    // Both the input length and the encoded length must fit in an EVP int.
    if (s.size() > (INT_MAX / 4) * 3)
        throw std::length_error("Base64 input too large");
    const size_t length = ((s.size() + 2) / 3) * 4;
    std::string out(length + 1, '\0'); // EVP_EncodeBlock appends a NUL.
    const int written = EVP_EncodeBlock(reinterpret_cast<unsigned char*>(out.data()),
                                        reinterpret_cast<const unsigned char*>(s.data()),
                                        static_cast<int>(s.size()));
    if (written != static_cast<int>(length))
        throw std::runtime_error("Base64 encoding failed");
    out.resize(length);
    return out;
}

std::string b64_decode(const std::string& s) {
    if (s.empty()) return {};
    if (s.size() > INT_MAX)
        throw std::length_error("Base64 input too large");
    if (s.size() % 4 != 0)
        throw std::runtime_error("Invalid Base64 length");

    constexpr std::string_view alphabet =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    const size_t padding = s.ends_with("==") ? 2 : s.ends_with('=') ? 1 : 0;
    const size_t symbols = s.size() - padding;
    if (s.find_first_not_of(alphabet) < symbols)
        throw std::runtime_error("Invalid Base64 character or padding");
    // The last symbol must have zero bits where the final byte was padded.
    const size_t last = alphabet.find(s[symbols - 1]);
    if ((padding == 1 && (last & 3)) || (padding == 2 && (last & 15)))
        throw std::runtime_error("Noncanonical Base64 padding bits");

    const size_t length = (s.size() / 4) * 3;
    std::string out(length, '\0');
    const int written = EVP_DecodeBlock(reinterpret_cast<unsigned char*>(out.data()),
                                        reinterpret_cast<const unsigned char*>(s.data()),
                                        static_cast<int>(s.size()));
    if (written != static_cast<int>(length))
        throw std::runtime_error("Base64 decoding failed");
    out.resize(length - padding);
    return out;
}

} // namespace sf
