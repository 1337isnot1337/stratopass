#include "sf.hpp"

#include <iostream>
#include <random>
#include <string_view>
#include <vector>

namespace {
using namespace std::string_literals;

void expect_rejection(const std::string& encoded) {
    try {
        sf::b64_decode(encoded);
    } catch (const std::runtime_error&) {
        return;
    }
    const std::vector<unsigned char> bytes(encoded.begin(), encoded.end());
    throw std::runtime_error("accepted invalid Base64 bytes " + sf::json(bytes).dump());
}

void test_invalid_base64() {
    for (const auto* input : {"A", "Zg", "Zg=", "Zm9v=", "====", "A===", "=AAA", "A=AA",
                              "AA=A", "Zg==Zm9v", "AA!A", "AA-A", "AA_A", "AA A", "AAA\n"})
        expect_rejection(input);
    expect_rejection("AA\0A"s);
    // Exercise the full upper half of the lookup table even when char is signed.
    for (int byte = 0x80; byte <= 0xff; ++byte)
        expect_rejection("AAA"s + static_cast<char>(byte));

    // Nonzero pad bits in variants of Zg==, Zm8= and Zm9vYmE=.
    for (const auto* input : {"Zh==", "Zo==", "Zm9=", "Zm+=", "Zm9vYmF="})
        expect_rejection(input);
}

void check_base64(const std::string& bytes, const std::string& encoded) {
    if (sf::b64_encode(bytes) != encoded)
        throw std::runtime_error("expected Base64 encoding " + encoded);
    if (sf::b64_decode(encoded) != bytes)
        throw std::runtime_error("incorrect Base64 decoding of " + encoded);
}

void test_base64() {
    // RFC 4648 section 10.
    check_base64("", "");
    check_base64("f", "Zg==");
    check_base64("fo", "Zm8=");
    check_base64("foo", "Zm9v");
    check_base64("foob", "Zm9vYg==");
    check_base64("fooba", "Zm9vYmE=");
    check_base64("foobar", "Zm9vYmFy");
    check_base64("\0"s, "AA==");
    check_base64("\0\xff"s, "AP8=");
    check_base64("\xfb\xff\0"s, "+/8A");

    std::mt19937 random(0x5eed);
    std::string bytes;
    for (int length = 1; length <= 512; ++length) {
        bytes.push_back(static_cast<char>(random() & 0xff));
        if (sf::b64_decode(sf::b64_encode(bytes)) != bytes)
            throw std::runtime_error("Base64 round trip failed at length " + std::to_string(length));
    }
}

void check_sha256(const std::string& bytes, const std::string& expected) {
    if (sf::sha256(bytes) != expected)
        throw std::runtime_error("incorrect SHA-256 for " + std::to_string(bytes.size()) + " bytes");
}

void check_sha256_base64(std::string_view bytes, std::string_view expected) {
    if (sf::sha256_base64(bytes) != expected)
        throw std::runtime_error("incorrect Base64 SHA-256 for " + std::to_string(bytes.size()) + " bytes");
}

void test_sha256() {
    check_sha256("", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    check_sha256("abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    check_sha256("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
                 "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1");
    std::string bytes;
    for (int i = 0; i < 256; ++i) bytes.push_back(static_cast<char>(i));
    check_sha256(bytes, "40aff2e9d2d8922e47afd4648e6967497158785fbd1da870e7110266bf944880");

    // Expected values from Python's base64.b64encode(hashlib.sha256(data).digest()).
    check_sha256_base64("", "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=");
    check_sha256_base64(bytes, "QK/y6dLYki5Hr9RkjmlnSXFYeF+9Hahw5xECZr+USIA=");
    // Compact receipt fields job, exit, o, od, e, ed with no final LF.
    check_sha256_base64("0123456789abcdef\n17\nAP8=\n3\ngAo=\n0",
                        "6/IbESCuH5My9FxsZJsFwI9HIamh6AxAgYagTUMwu50=");
}
} // namespace

int main() try {
    test_invalid_base64();
    test_base64();
    test_sha256();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "codec test failed: " << e.what() << '\n';
    return 1;
}
