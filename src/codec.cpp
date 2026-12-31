#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#endif

#include "sf.hpp"

#include <array>
#include <climits>
#include <string_view>
#ifdef _WIN32
#include <windows.h>
#include <bcrypt.h>
#include <wincrypt.h>
#else
#include <openssl/evp.h>
#endif

namespace sf {
namespace {
using Sha256Digest = std::array<unsigned char, 32>;

Sha256Digest raw_sha256(std::string_view s) {
    Sha256Digest digest;
#ifdef _WIN32
    if (s.size() > ULONG_MAX)
        throw std::length_error("SHA-256 input too large");
    // BCryptHash declares its read-only input as a mutable pointer.
    auto* input = reinterpret_cast<PUCHAR>(const_cast<char*>(s.data()));
    if (BCryptHash(BCRYPT_SHA256_ALG_HANDLE, nullptr, 0, input, static_cast<ULONG>(s.size()),
                   digest.data(), static_cast<ULONG>(digest.size())) < 0)
        throw std::runtime_error("SHA-256 failed");
#else
    unsigned int length = 0;
    if (EVP_Digest(s.data(), s.size(), digest.data(), &length, EVP_sha256(), nullptr) != 1 ||
        length != digest.size())
        throw std::runtime_error("SHA-256 failed");
#endif
    return digest;
}
} // namespace

std::string sha256(std::string_view s) {
    const auto digest = raw_sha256(s);
    constexpr char hex[] = "0123456789abcdef";
    std::string out(2 * digest.size(), '\0');
    for (size_t i = 0; i < digest.size(); ++i) {
        out[2 * i] = hex[digest[i] >> 4];
        out[2 * i + 1] = hex[digest[i] & 15];
    }
    return out;
}

std::string sha256_base64(std::string_view s) {
    const auto digest = raw_sha256(s);
    return b64_encode(std::string(reinterpret_cast<const char*>(digest.data()), digest.size()));
}

std::string b64_encode(const std::string& s) {
    if (s.empty()) return {};
    // Both the input length and the encoded length must fit in an EVP int.
    if (s.size() > (INT_MAX / 4) * 3)
        throw std::length_error("Base64 input too large");
    const size_t length = ((s.size() + 2) / 3) * 4;
    std::string out(length + 1, '\0'); // Both encoders append a NUL.
#ifdef _WIN32
    DWORD written = static_cast<DWORD>(out.size());
    if (!CryptBinaryToStringA(reinterpret_cast<const BYTE*>(s.data()), static_cast<DWORD>(s.size()),
                              CRYPT_STRING_BASE64 | CRYPT_STRING_NOCRLF, out.data(), &written) ||
        written != length)
        throw std::runtime_error("Base64 encoding failed");
#else
    const int written = EVP_EncodeBlock(reinterpret_cast<unsigned char*>(out.data()),
                                        reinterpret_cast<const unsigned char*>(s.data()),
                                        static_cast<int>(s.size()));
    if (written != static_cast<int>(length))
        throw std::runtime_error("Base64 encoding failed");
#endif
    out.resize(length);
    return out;
}

std::string b64_decode(const std::string& s) {
    if (s.empty()) return {};
    if (s.size() > INT_MAX)
        throw std::length_error("Base64 input too large");
    if (s.size() % 4 != 0)
        throw std::runtime_error("Invalid Base64 length");

    // Validate each byte and recover the final sextet with one lookup per symbol.
    static constexpr auto values = [] {
        constexpr std::string_view alphabet =
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        std::array<signed char, UCHAR_MAX + 1> table{};
        table.fill(-1);
        signed char index = 0;
        for (unsigned char c : alphabet) table[c] = index++;
        return table;
    }();
    const size_t padding = s.ends_with("==") ? 2 : s.ends_with('=') ? 1 : 0;
    const size_t symbols = s.size() - padding;
    int last = 0;
    for (unsigned char c : std::string_view(s).substr(0, symbols)) {
        last = values[c];
        if (last < 0) throw std::runtime_error("Invalid Base64 character or padding");
    }
    // The last symbol must have zero bits where the final byte was padded.
    if ((padding == 1 && (last & 3)) || (padding == 2 && (last & 15)))
        throw std::runtime_error("Noncanonical Base64 padding bits");

    const size_t length = (s.size() / 4) * 3;
    std::string out(length, '\0');
#ifdef _WIN32
    DWORD written = static_cast<DWORD>(length);
    if (!CryptStringToBinaryA(s.data(), static_cast<DWORD>(s.size()), CRYPT_STRING_BASE64 | CRYPT_STRING_STRICT,
                              reinterpret_cast<BYTE*>(out.data()), &written, nullptr, nullptr) ||
        written != length - padding)
        throw std::runtime_error("Base64 decoding failed");
#else
    const int written = EVP_DecodeBlock(reinterpret_cast<unsigned char*>(out.data()),
                                        reinterpret_cast<const unsigned char*>(s.data()),
                                        static_cast<int>(s.size()));
    if (written != static_cast<int>(length))
        throw std::runtime_error("Base64 decoding failed");
#endif
    out.resize(length - padding);
    return out;
}

} // namespace sf
