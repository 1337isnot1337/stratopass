#include "sf.hpp"
#include <algorithm>
#include <zlib.h>

namespace sf {
namespace {
// Stop if compression cannot save at least 64 bytes. Limit the time spent
// compressing large binary transfers that can go straight to SSH.
std::string packed_bytes(const std::string& input, bool binary, int level) {
    if (input.size() < 192 || input.size() > 4 * 1024 * 1024) return {};
    const auto size = static_cast<uLong>(input.size());
    uLongf len = binary && size >= 64 * 1024 ? 3 * (size / 4) : size - 64;
    std::string packed(len, '\0');
    if (compress2(reinterpret_cast<Bytef*>(packed.data()), &len,
                  reinterpret_cast<const Bytef*>(input.data()), size, level) != Z_OK ||
        len + 64 >= size)
        return {};
    packed.resize(len);
    return packed;
}

std::string decoded_bytes(const std::string& input, int level) {
    const auto packed = packed_bytes(input, false, level);
    if (!packed.empty())
        return "__import__('zlib').decompress(b.b64decode('" + b64_encode(packed) + "'))";
    return "b.b64decode('" + b64_encode(input) + "')";
}

std::string decoded_input(const Script& bytes, Script* frame, const char* name, int level,
                          CommandPreview::Input* previous) {
    // Text-only transports still need a self-contained Python program.
    if (!frame) {
        if (!previous || bytes->size() < 4096) return decoded_bytes(*bytes, level);
        // Repeated files may be framed in a new buffer. Match the bytes, never
        // just a length or a filename. The two compression levels can differ.
        if (!previous->bytes || (previous->bytes != bytes && *previous->bytes != *bytes))
            *previous = {bytes, {}, {}};
        auto& text = level == Z_BEST_SPEED ? previous->fast : previous->compact;
        if (!text) text = std::make_shared<const std::string>(decoded_bytes(*bytes, level));
        return *text;
    }
    auto packed = packed_bytes(*bytes, true, level);
    if (packed.empty()) {
        *frame = bytes;
        return name;
    }
    *frame = std::make_shared<const std::string>(std::move(packed));
    return std::string("__import__('zlib').decompress(") + name + ")";
}

// Python decodes -c as an argument. Let its file tokenizer handle a BOM or
// an encoding declaration on either of the first two physical lines instead.
bool inline_python(const std::string& body, bool utf8_checked) {
    if (body.starts_with("\xef\xbb\xbf")) return false;
    std::string_view lines = body;
    for (int i = 0; i < 2; ++i) {
        const auto end = lines.find_first_of("\r\n");
        const auto line = lines.substr(0, end);
        const auto first = line.find_first_not_of(" \t\f");
        if (first != line.npos && line[first] == '#' &&
            (line.find("coding:") != line.npos || line.find("coding=") != line.npos))
            return false;
        if (end == lines.npos) break;
        lines.remove_prefix(end + (lines.substr(end, 2) == "\r\n" ? 2 : 1));
    }
    if (!utf8_checked) {
        try {
            (void)json(body).dump();
        } catch (const json::type_error&) {
            return false;
        }
    }
    return true;
}

Script script_bytes(const Job& j) {
    if (j.script.empty() || j.script_body) return j.script_body;
    return std::make_shared<const std::string>(read_file(j.script, 1024 * 1024));
}

bool gemini_id(const std::string& id) {
    return id.size() == 16 && id.find_first_not_of("0123456789abcdef") == id.npos;
}

// These bytes are sent to a VM on every request. Encode inputs separately
// from code and keep just the requested suffix of each pipe in memory.
std::string program(const Job& j, const Script& bytes, CaptureInputs* frames, int level,
                    CommandPreview* preview = nullptr, bool keep_receipt = false) {
    if (frames) *frames = {};
    if (j.script.empty() && (j.argv.empty() || j.argv.front().empty()))
        throw std::invalid_argument("Expected a command or script");
    if (j.timeout <= 0 || j.tail < 0)
        throw std::invalid_argument("Invalid timeout or tail size");

    std::string source;
    if (j.provider == "claude")
        source = "import os\nif os.environ.get('CLAUDE_CODE_REMOTE') != 'true': raise SystemExit(125)\n";
    source += "import os,json,hashlib,subprocess as sp,select,base64 as b\n"
              "from time import monotonic as now\n";
    // A JSON string is also a quoted Python string here. Its escaped line
    // breaks keep even nested shell heredocs inside the outer PY delimiter.
    const bool grok = j.provider == "grok";
    const bool readable = j.provider == "codex-agent" || grok;
    // Codex can pass a visible list directly to Popen. Omit the empty
    // argument list for scripts without positional parameters.
    std::string args = "a";
    if (readable) {
        args = j.argv.empty() ? "" : json(j.argv).dump();
        // Force UTF-8 for non-ASCII arguments even on a VM with an ASCII locale.
        if (!std::all_of(args.begin(), args.end(), [](unsigned char c) { return c < 128; }))
            args = "list(map(str.encode," + args + "))";
    } else if (j.argv.empty()) {
        // Splitting empty bytes would yield one empty argument.
        source += "a=[]\n";
    } else {
        std::string packed;
        for (size_t i = 0; i < j.argv.size(); ++i) {
            const auto& arg = j.argv[i];
            if (arg.find('\0') != std::string::npos)
                throw std::invalid_argument("NUL in command argument");
            if (i) packed += '\0';
            packed += arg;
        }
        const bool single = j.argv.size() == 1;
        source += single ? "a=[" : "a=";
        source += decoded_bytes(packed, level);
        source += single ? "]\n" : ".split(b'\\0')\n";
    }
    std::string pass;
    if (!j.script.empty()) {
        const auto& body = *bytes;
        const auto script = readable ? json(body).dump() + ".encode()"
                                     : decoded_input(bytes, frames ? &frames->script : nullptr, "script",
                                                     level, preview ? &preview->script : nullptr);
        std::string prefix;
        // The VM may have no writable temporary directory. Small scripts fit
        // in one exec argument. Python supplies '-c' as argv[0] itself.
        if (body.size() <= 96 * 1024 && (!j.python_script || inline_python(body, readable))) {
            if (j.python_script)
                prefix = "['python3','-X','utf8','-c'," + script + "]";
            else
                prefix = "['/bin/sh','-c','--'," + script + ",'stratopass']";
        } else {
            // Avoid Linux's per-argument size limit for larger scripts.
            source += "body=" + script + R"py(
fds=()
try:
 with os.fdopen(os.memfd_create('script'),'wb') as script:
    script.write(body)
    script.flush()
    with open('/proc/self/fd/'+str(script.fileno()),'rb') as reader:
        import fcntl
        fd=fcntl.fcntl(reader,fcntl.F_DUPFD_CLOEXEC,3)
        path='/proc/self/fd/'+str(fd)
        fds=(fd,)
except (AttributeError,OSError):
 import tempfile
 script=tempfile.NamedTemporaryFile()
 script.write(body)
 script.flush()
 path=script.name
del body
)py";
            prefix = j.python_script ? "['python3','-X','utf8',path]" : "['/bin/sh',path]";
            pass = ",pass_fds=fds";
        }
        if (readable) {
            if (!args.empty()) prefix += "+" + args;
            args.swap(prefix);
        } else {
            source += "a[:0]=" + prefix + "\n";
        }
    }
    const bool feed = j.stdin_body && !j.stdin_body->empty();
    // Fill and close an empty pipe before spawning the reader. One write up
    // to the POSIX minimum PIPE_BUF fits even if the child never reads stdin.
    const bool small_stdin = (readable || j.capture) && feed && j.stdin_body->size() <= 512;
    const bool multiplex = feed && !small_stdin;
    if (feed) {
        const auto input = decoded_input(j.stdin_body, frames ? &frames->input : nullptr, "payload",
                                         level, preview ? &preview->input : nullptr);
        if (small_stdin)
            source += "rd,w=os.pipe()\nos.write(w," + input + ")\nos.close(w)\n";
        else
            source += "data=memoryview(" + input + ")\n";
    }
    source += "end=now()+" + std::to_string(j.timeout) + "\n";
    if (keep_receipt) {
        // Direct Bash output is lost with the local client, while this program
        // keeps running. Hold a lock on a private file that later receives the
        // receipt for saved_receipt_command.
        source += "J=" + json(j.id).dump() + R"py(
L=None
try:
 import fcntl
 u=os.getuid()
 d='/tmp/stratopass-%d/'%u
 os.makedirs(d,0o700,True)
 m=os.lstat(d[:-1])
 if m.st_uid==u and m.st_mode&0o170077==0o40000:
  L=open(d+J,'w')
  fcntl.flock(L,fcntl.LOCK_EX)
  for o in sorted((d+o for o in os.listdir(d)),key=os.path.getmtime)[:-32]: os.remove(o)
except OSError: pass
)py";
    }
    if (grok) {
        // Agents may repeat a command that moved to the background. A repeat
        // waits for the first run's receipt and never starts the program again.
        // The first run holds a lock, so a repeat stops waiting if that run died.
        source += "import fcntl,tempfile,time\nT=tempfile.gettempdir()\ng=T+'/stratopass-'+" + json(j.id).dump() + R"py(
n=tempfile.mkdtemp(dir=T)
L=os.open(n,os.O_RDONLY)
fcntl.flock(L,fcntl.LOCK_EX)
os.mkdir(n+'/l')
try: os.rename(n,g)
except OSError:
 os.rmdir(n+'/l')
 os.rmdir(n)
 L=os.open(g,os.O_RDONLY)
 while not os.path.exists(g+'/r'):
  try: fcntl.flock(L,fcntl.LOCK_EX|fcntl.LOCK_NB)
  except OSError:
   if now()>end: raise SystemExit(125)
   time.sleep(1)
  else:
   if not os.path.exists(g+'/r'): raise SystemExit(125)
 print(open(g+'/r').read())
 raise SystemExit
)py";
    }
    const auto cwd = j.cwd.empty() ? std::string{} : ",cwd=b.b64decode('" + b64_encode(j.cwd) + "')";
    if (!j.git_commit.empty())
        source += "try: h=sp.run(['git','rev-parse','--verify','-q','HEAD'],stdin=sp.DEVNULL,stdout=-1,"
                  "stderr=sp.DEVNULL,timeout=10" + cwd + ").stdout[:12]\nexcept Exception: h=b''\n";
    if (!j.vars.empty()) {
        if (readable) {
            source += "os.environb.update((k.encode(),v.encode()) for k,v in " + json(j.vars).dump() + ".items())\n";
        } else {
            source += "os.environb.update({";
            for (const auto& [name, value] : j.vars)
                source += "b'" + name + "':" + decoded_bytes(value, level) + ",";
            source += "})\n";
        }
    }
    // Don't reap the leader while a descendant can still hold either pipe.
    // The process group stays addressable if we hit the deadline first.
    const auto tail = std::to_string(j.tail);
    const bool agent = readable || j.provider == "claude";
    const bool counts_only = readable && !j.tail;
    source += "s=[0,0]\n";
    if (j.tail <= 4096) {
        if (!counts_only) source += "buf=[b'']*2\n";
        if (!j.tail) {
            // Count both pipes with one reusable buffer, retaining no data.
            source += "block=bytearray(65536)\n";
        } else if (agent) {
            // Keep the shorter spelling in model requests.
            source += "def keep(i,x):\n s[i]+=len(x)\n buf[i]=(buf[i]+x)[-" + tail + ":]\n";
        } else {
            // Copy only the part of each chunk and previous tail that survives.
            source += "def keep(i,x,N=" + tail + "):\n n=len(x)\n s[i]+=n\n"
                      " buf[i]=x[-N:] if n>=N else buf[i][n-N:]+x\n";
        }
    } else {
        source += "buf=[bytearray(),bytearray()]\ndef keep(i,x):\n s[i]+=len(x)\n"
                  " buf[i]+=x\n del buf[i][:-" + tail + "]\n";
    }
    // Dock and CloudSSH cancel by signalling only the wrapper's process group.
    const bool supervised = j.provider == "dock" || j.provider == "raft";
    if (supervised)
        source += R"py(import signal
p=z=None
def stop(*_):
 global z
 z=1
 if p:
  if p.returncode is None:
   try: os.killpg(p.pid,9)
   except OSError: pass
  os._exit(143)
signal.signal(15,stop)
)py";
    source += "try: p=sp.Popen(";
    source += args;
    source += ",stdin=";
    source += small_stdin ? "rd" : multiplex ? "-1" : "sp.DEVNULL";
    source += ",stdout=-1,stderr=-1,start_new_session=True" + cwd + pass + R"py()
except OSError as e:
)py";
    source += j.tail ? " keep(1,(e.strerror+'\\n').encode())\n" : " s[1]=len((e.strerror+'\\n').encode())\n";
    source += " rc=127 if e.errno==2 else 126\n";
    if (supervised) source += " if z: os._exit(143)\n";
    source += "else:\n";
    if (supervised) source += " if z: stop()\n";
    source += R"py( q={p.stdout:0,p.stderr:1}
 try:
)py";
    source += multiplex ? "  w=[p.stdin]\n  while q or (w and p.poll() is None):\n" : "  while q:\n";
    source += R"py(   t=end-now()
   if t<=0: raise TimeoutError
)py";
    if (multiplex) {
        // One PIPE_BUF write per readiness notification cannot block pipe drains.
        // After both outputs close, a descendant may still hold stdin open.
        source += R"py(   reads,writes,_=select.select(q,w,[],t if q else min(t,.1))
   if writes:
    try: data=data[os.write(p.stdin.fileno(),data[:select.PIPE_BUF]):]
    except BrokenPipeError: data=None
    if not data: w.pop().close()
   for f in reads:
)py";
    } else {
        source += "   for f in select.select(q,[],[],t)[0]:\n";
    }
    source += j.tail ? "    x=f.read1(65536)\n    if x: keep(q[f],x)\n"
                     : "    n=f.readinto1(block)\n    if n: s[q[f]]+=n\n";
    source += R"py(    else: del q[f]
  rc=p.wait(max(0,end-now()))
 except (TimeoutError,sp.TimeoutExpired): rc=124
 finally:
  if p.returncode is None:
   try: os.killpg(p.pid,9)
)py";
    // macOS SSH hosts report EPERM when only the exited leader remains in the group.
    source += j.capture ? "   except OSError: p.kill()\n" : "   except ProcessLookupError: p.kill()\n";
    source += "   p.wait()\n";
    if (small_stdin) source += "finally: os.close(rd)\n";
    // The importer strips this trailer. The CLI requires room for it in the tail.
    if (!j.git_commit.empty())
        source += "keep(1,b'[stratopass-git:'+(h if len(h)==12 else b'-'*12)+b']')\n";
    source += "r=dict(job=" + (keep_receipt ? std::string("J") : json(j.id).dump()) + ",exit=rc if rc>=0 else 128-rc";
    source += counts_only ? ",o='',od=s[0],e='',ed=s[1])\n" : ")\n";
    // Compact receipts bind both streams, counts, job and exit together.
    // Dict insertion order here is also the digest order in receipt.cpp.
    if (agent) {
        const std::string digest = R"py(hashlib.sha256('\n'.join(map(str,r.values())).encode()).digest())py";
        if (counts_only) {
            source += "r['h']=b.b64encode(" + digest + ").decode()\n";
        } else {
            source += R"py(B=lambda x:b.b64encode(x).decode()
for k,x,n in zip('oe',buf,s):r[k],r[k+'d']=B(x),n-len(x)
r['h']=B()py" + digest + ")\n";
        }
    } else {
        // SSH streams the wrapper to Python. Gemini needs room for the
        // Base64 fallback near the 128 KiB argument limit.
        const bool pack = j.tail >= 8192 && (j.capture || (j.provider == "gemini" && source.size() < 95 * 1024));
        source += "for k,x,total in zip(['stdout','stderr'],buf,s):\n";
        if (pack) {
            source += R"py( try: y=__import__('zlib').compress(x,1) if len(x)>=1024 else x
 except ImportError: y=x
 c=len(y)+128<len(x)
 r[k+('_zlib' if c else '')]=b.b64encode(y if c else x).decode()
)py";
        } else {
            source += " r[k]=b.b64encode(x).decode()\n";
        }
        source += R"py( r[k+'_dropped']=total-len(x)
 r[k+'_sha256']=hashlib.sha256(x).hexdigest()
)py";
    }
    if (grok) {
        source += R"py(r=json.dumps(r,separators=(',',':'))
try:
 with open(g+'/t','w') as f: f.write(r)
 os.rename(g+'/t',g+'/r')
except OSError: pass
print(r)
)py";
        return source;
    }
    if (keep_receipt) {
        source += R"py(r=json.dumps(r,separators=(',',':'))
try:
 if L:
  L.write(r)
  L.close()
except OSError: pass
print(r)
)py";
        return source;
    }
    source += "print(json.dumps(r,separators=(',',':')))\n";
    return source;
}

std::string encoded_command(const Job& j, const Script& bytes, int level, CommandPreview* preview) {
    auto source = program(j, bytes, nullptr, level, preview, j.provider == "gemini" && gemini_id(j.id));
    // Dock takes Python directly as one argument. Gemini and Raft take shell text.
    if (j.provider == "dock") return source;
    // Gemini and Raft need one printable shell command. Leave the encoded
    // data intact inside a single shell-quoted Python bytes literal.
    constexpr char hex[] = "0123456789abcdef";
    std::string command = "python3 -I -c 'exec(b\"";
    command.reserve(source.size() + 512);
    for (unsigned char c : source) {
        if (c == '\n') {
            command += "\\n";
        } else if (c < 32 || c > 126 || c == '\'' || c == '"' || c == '\\') {
            command += "\\x";
            command += hex[c >> 4];
            command += hex[c & 15];
        } else {
            command += static_cast<char>(c);
        }
    }
    command += "\")'";

    // Only encode the whole wrapper when escaping would cost more.
    constexpr std::string_view prefix = "python3 -I -c 'import base64;exec(base64.b64decode(\"";
    constexpr std::string_view suffix = "\"))'";
    if (command.size() > prefix.size() + 4 * ((source.size() + 2) / 3) + suffix.size()) {
        command = prefix;
        command += b64_encode(source);
        command += suffix;
    } else if (j.provider == "gemini" && j.id.size() == 16 && j.id.find_first_not_of(hex) == j.id.npos) {
        // A clipped command echo can start with an unmatched bracket. Keep the
        // complete job ID unique to the reply so the echo cannot look like an
        // earlier claim. Python joins adjacent string literals. Four escaped
        // quotes take the same space as the two hexadecimal escapes.
        const auto literal = "\\x22" + j.id + "\\x22";
        const auto pos = command.rfind(literal);
        if (pos != command.npos)
            command.replace(pos, literal.size(), "\\\"" + j.id.substr(0, 8) +
                                                 "\\\"\\\"" + j.id.substr(8) + "\\\"");
    }
    return command;
}

} // namespace

std::string python_source(const Job& j, CaptureInputs* frames) {
    return program(j, script_bytes(j), frames, Z_BEST_SPEED);
}

std::string remote_command(const Job& j, CommandPreview* preview) {
    const auto bytes = script_bytes(j);
    {
        auto command = encoded_command(j, bytes, Z_BEST_SPEED, preview);
        const auto limit = command_limit(j.provider);
        if (!limit.bytes || command.size() < limit.bytes) return command;
    }
    // Repack the same snapshot locally. Each transport checks the new
    // size before launching their client. No second dispatch is possible.
    return encoded_command(j, bytes, Z_BEST_COMPRESSION, preview);
}

std::string saved_receipt_command(const std::string& id, int seconds) {
    if (!gemini_id(id)) throw std::invalid_argument("Invalid job ID");
    // Wait while the original program holds its lock, then print its receipt once.
    std::string source = "import os,json,time,fcntl\nJ='" + id + "'\nend=time.monotonic()+" +
        std::to_string(seconds) + R"py(
u=os.getuid()
d='/tmp/stratopass-%d/'%u
out='stratopass-lost-'+J
try:
 m=os.lstat(d[:-1])
 if m.st_uid==u and m.st_mode&0o170077==0o40000:
  with open(d+J) as f:
   while True:
    try: fcntl.flock(f,fcntl.LOCK_SH|fcntl.LOCK_NB)
    except OSError:
     if time.monotonic()>end: break
     time.sleep(1)
     continue
    r=f.read(4194304)
    os.remove(d+J)
    if json.loads(r).get('job')==J and r.isprintable(): out=r
    break
except Exception: pass
print(out)
)py";
    // agy shows pastes of up to 1000 characters inline, wrapped across rows.
    // Pad this one so it folds like an ordinary command and can be verified.
    source.resize(std::max<size_t>(source.size(), 1536), '\n');
    // Base64 keeps the job ID and brackets out of the echoed command.
    return "python3 -I -c 'import base64;exec(base64.b64decode(\"" + b64_encode(source) + "\"))'";
}

std::string make_prompt(const Job& j) {
    if (j.provider == "claude")
        return "Run `python3 -I -B stratopass_job.py` once in the cloud VM. "
               "Return only its exact JSON output.";
    if (j.provider == "grok")
        return "Run the shell command below exactly once, unchanged, and wait up to " +
               std::to_string(j.timeout) + " seconds for it to finish, even if it moves to the background. "
               "Do not edit, commit or push files. Reply with only the JSON line it prints.\n"
               "python3 -I - <<'PY'\n" + python_source(j) + "PY\n";
    return "Run once in cloud VM. Exact JSON output only.\n"
           "python3 -I - <<'PY'\n" + python_source(j) + "PY\n";
}
} // namespace sf
