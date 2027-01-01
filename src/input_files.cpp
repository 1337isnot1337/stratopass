#include "sf.hpp"

#include <algorithm>
#include <set>
#include <utility>

namespace sf {
namespace {
std::string relative_name(std::string path) {
#ifdef _WIN32
    std::replace(path.begin(), path.end(), '\\', '/');
#endif
    if (path.starts_with('-')) throw std::runtime_error("use ./ before --file paths starting with -");
    std::string_view name = path;
    while (name.starts_with("./")) name.remove_prefix(2);
    if (name.empty() || name.find_first_of(":\\") != name.npos)
        throw std::runtime_error("--file requires a relative path with forward slashes");
    for (size_t i = 0;;) {
        const auto end = name.find('/', i);
        const auto part = name.substr(i, end - i);
#ifdef _WIN32
        if (part.ends_with('.') || part.ends_with(' '))
            throw std::runtime_error("--file path components cannot end in a dot or space on Windows");
#endif
        if (part.empty() || part == "." || part == "..")
            throw std::runtime_error("--file requires a relative path without empty or parent components");
        if (end == name.npos) break;
        i = end + 1;
    }
    return std::string(name);
}
} // namespace

// Frame the exact snapshots on the existing binary stdin channel. Names,
// lengths and contents all count toward the transport's input limit.
FileInput file_input(const Args &paths, const Script &selection, size_t limit, bool validate_only,
                     const std::function<Script(const std::string &)> &load) {
    std::set<std::string> names;
    // Terminal previews need the actual frame to check the encoded limit.
    // Other previews can validate each header and file without a joined copy.
    auto input = validate_only ? nullptr : std::make_shared<std::string>();
    auto add = [&](const std::string &path) {
        auto name = relative_name(path);
        if (!names.insert(name).second) throw std::runtime_error("duplicate --file path");
        Script body;
        try {
            body = load(path);
        } catch (const std::exception &) {
            throw std::runtime_error("cannot read --file input or size limit exceeded "
                                     "(1 MiB per job, 4 MiB across batch inputs)");
        }
        std::string header;
        try {
            header = json::array({name, body->size()}).dump() + "\n";
        } catch (const json::type_error &) {
            throw std::runtime_error("--file paths must be valid UTF-8");
        }
        const auto size = header.size() + body->size();
        if (size > limit)
            throw std::runtime_error("--file inputs exceed 1 MiB including names and framing");
        limit -= size;
        if (input) input->append(header).append(*body);
    };
    for (const auto &path : paths) add(path);
    if (selection) {
        // Read one path at a time. A large list never becomes a second argv.
        if (selection->empty() || selection->back() != '\0')
            throw std::runtime_error("--files0-from requires NUL-terminated paths");
        for (size_t begin = 0; begin < selection->size();) {
            const auto end = selection->find('\0', begin);
            if (end == begin) throw std::runtime_error("empty path in --files0-from");
            add(selection->substr(begin, end - begin));
            begin = end + 1;
        }
    }
    return {std::move(input), names.size()};
}

void file_command(Job &job) {
    // The child only starts after all files arrive. It inherits the normal
    // output pipes and deadline, and gets EOF on stdin.
    static constexpr auto source = R"py(import json,os,subprocess,sys,tempfile
from pathlib import Path
src=sys.stdin.buffer
count,parent,expected=sys.argv[1:4]
total=0
try:
 with tempfile.TemporaryDirectory(dir=parent or None,prefix="stratopass-") as root:
  for _ in range(int(count)):
   header=src.readline()
   name,size=json.loads(header)
   path=Path(name)
   if path.anchor or ".." in path.parts or not path.parts or not 0<=size<=1048576:
    raise ValueError
   data=src.read(size)
   if len(data)!=size: raise ValueError
   total+=len(header)+size
   dest=Path(root)/path
   dest.parent.mkdir(parents=True,exist_ok=True)
   with dest.open("xb") as out: out.write(data)
  if src.read(1): raise ValueError
  if expected:
   if total!=int(expected): raise ValueError
   os.write(5,b".")
   os.close(5)
  try:
   rc=subprocess.call(sys.argv[4:],cwd=root,stdin=subprocess.DEVNULL)
  except OSError as e:
   print("Could not start program",file=sys.stderr)
   rc=127 if isinstance(e,FileNotFoundError) else 126
except (OSError,ValueError,TypeError,OverflowError):
 print("Could not stage or clean up --file inputs",file=sys.stderr)
 sys.exit(125)
sys.exit(rc if rc>=0 else 128-rc)
)py";
    const char *python = "python3";
#ifdef _WIN32
    if (job.provider == "local") python = "python.exe";
#endif
    const bool raw_ssh = !job.capture && (job.provider == "codex" || job.provider == "ssh");
    const auto expected = raw_ssh ? std::to_string(job.stdin_body->size()) : "";
    job.argv.insert(job.argv.begin(), {python, "-I", "-S", "-c", source, std::to_string(job.files),
                                       job.cwd.empty() ? "" : ".", expected});
}
} // namespace sf
