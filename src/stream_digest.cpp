#include "transfer_stream.hpp"

#include <array>
#include <utility>
#ifdef _WIN32
#include <algorithm>
#include <climits>
#include <windows.h>
#include <bcrypt.h>
#else
#include <openssl/evp.h>
#endif

namespace sf {
struct StreamDigest::Impl {
#ifdef _WIN32
    BCRYPT_HASH_HANDLE ctx = nullptr;
    ~Impl() { if (ctx) BCryptDestroyHash(ctx); }
#else
    EVP_MD_CTX* ctx = EVP_MD_CTX_new();
    ~Impl() { EVP_MD_CTX_free(ctx); }
#endif
    std::string finish();
};

StreamDigest::StreamDigest() : impl(std::make_unique<Impl>()) {
#ifdef _WIN32
    const bool ok = BCryptCreateHash(BCRYPT_SHA256_ALG_HANDLE, &impl->ctx, nullptr, 0,
                                     nullptr, 0, 0) >= 0;
#else
    const bool ok = impl->ctx && EVP_DigestInit_ex(impl->ctx, EVP_sha256(), nullptr) == 1;
#endif
    if (!ok) throw std::runtime_error("SHA-256 initialization failed");
}

StreamDigest::~StreamDigest() = default;

void StreamDigest::update(std::string_view bytes) {
    if (!impl) throw std::logic_error("SHA-256 context is closed");
    while (!bytes.empty()) {
#ifdef _WIN32
        // BCrypt takes a 32-bit length and a mutable pointer to read-only input.
        const auto count = static_cast<ULONG>(std::min<size_t>(bytes.size(), ULONG_MAX));
        auto* input = reinterpret_cast<PUCHAR>(const_cast<char*>(bytes.data()));
        const bool ok = BCryptHashData(impl->ctx, input, count, 0) >= 0;
#else
        const auto count = bytes.size();
        const bool ok = EVP_DigestUpdate(impl->ctx, bytes.data(), count) == 1;
#endif
        if (!ok) {
            impl.reset();
            throw std::runtime_error("SHA-256 update failed");
        }
        bytes.remove_prefix(count);
    }
}

std::string StreamDigest::snapshot() const {
    if (!impl) throw std::logic_error("SHA-256 context is closed");
    Impl copy;
#ifdef _WIN32
    const bool ok = BCryptDuplicateHash(impl->ctx, &copy.ctx, nullptr, 0, 0) >= 0;
#else
    const bool ok = copy.ctx && EVP_MD_CTX_copy_ex(copy.ctx, impl->ctx) == 1;
#endif
    if (!ok) throw std::runtime_error("SHA-256 context copy failed");
    return copy.finish();
}

std::string StreamDigest::finish() {
    if (!impl) throw std::logic_error("SHA-256 context is closed");
    auto state = std::move(impl);
    return state->finish();
}

std::string StreamDigest::Impl::finish() {
    std::array<unsigned char, 32> digest;
#ifdef _WIN32
    const bool ok = BCryptFinishHash(ctx, digest.data(), static_cast<ULONG>(digest.size()), 0) >= 0;
#else
    unsigned int length = 0;
    const bool ok = EVP_DigestFinal_ex(ctx, digest.data(), &length) == 1 && length == digest.size();
#endif
    if (!ok) throw std::runtime_error("SHA-256 finalization failed");

    constexpr char hex[] = "0123456789abcdef";
    std::string out(2 * digest.size(), '\0');
    for (size_t i = 0; i < digest.size(); ++i) {
        out[2 * i] = hex[digest[i] >> 4];
        out[2 * i + 1] = hex[digest[i] & 15];
    }
    return out;
}
} // namespace sf
