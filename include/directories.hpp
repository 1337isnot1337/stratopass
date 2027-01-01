#pragma once

#include "sf.hpp"

#ifndef _WIN32
#include <cerrno>
#include <sys/stat.h>
#endif

namespace sf {

// A default POSIX ACL can override umask. Request owner-only access in mkdir
// itself, including for new parents. Callers validate or reject existing paths.
inline bool create_private_directory(const fs::path &dir, bool parents = false) {
#ifdef _WIN32
    return parents ? fs::create_directories(dir) : fs::create_directory(dir);
#else
    if (::mkdir(dir.c_str(), 0700) == 0) return true;
    const int error = errno;
    if (error == EEXIST) return false;
    if (error == ENOENT && parents && dir.has_parent_path() && dir.parent_path() != dir) {
        create_private_directory(dir.parent_path(), true);
        return create_private_directory(dir);
    }
    throw fs::filesystem_error("create private directory", dir, {error, std::generic_category()});
#endif
}

} // namespace sf
