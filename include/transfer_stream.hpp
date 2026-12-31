#pragma once
#include "sf.hpp"

namespace sf {
class StreamDigest {
    struct Impl;
    std::unique_ptr<Impl> impl;

  public:
    StreamDigest();
    ~StreamDigest();
    void update(std::string_view bytes);
    std::string snapshot() const; // digest of the prefix, without closing the stream
    std::string finish(); // lowercase SHA-256, one call
};

// Keep the source handle open and verify each block against the first pass.
class Upload {
    struct Impl;
    std::unique_ptr<Impl> impl;

  public:
    Upload(const fs::path& path, size_t limit);
    ~Upload();
    const std::string& digest() const;
    std::string_view next(); // empty means verified EOF
};

// Write a private file beside the destination. Publish never overwrites.
class Download {
    struct Impl;
    std::unique_ptr<Impl> impl;

  public:
    explicit Download(const fs::path& path);
    ~Download();
    void write(std::string_view data);
    void publish();
};
} // namespace sf
