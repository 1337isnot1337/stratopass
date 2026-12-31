"""Compare legacy and compact receipt sizes for Codex agent and Claude, excluding the print newline."""
from base64 import b64encode
from hashlib import sha256
import json


JOB = "0123456789abcdef"


def encoded(data):
    return b64encode(data).decode("ascii")


def size(receipt):
    return len(json.dumps(receipt, separators=(",", ":")).encode("ascii"))


def compare():
    # Each fixture gives the exit code, retained tails and omitted counts.
    binary = bytes(range(256))
    full = binary * 2
    cases = (
        ("hello", 0, b"hello\n", b"", 0, 0),
        ("empty", 0, b"", b"", 0, 0),
        ("omission", 0, b"\xff", b"\x00", 4095, 1023),
        ("binary_512", 0, full, b"", 0, 0),
        ("both_512", 0, full, full[::-1], 0, 0),
        ("tail_0", 0, b"", b"", len(full), len(full)),
        ("both_2300", 23, (binary * 12)[-2300:], (binary[::-1] * 10)[-2300:], 772, 260),
    )
    report = {}
    for name, code, out, err, od, ed in cases:
        o, e = encoded(out), encoded(err)
        legacy = dict(job=JOB, exit=code, stdout=o, stdout_dropped=od, stdout_sha256=sha256(out).hexdigest(),
                      stderr=e, stderr_dropped=ed, stderr_sha256=sha256(err).hexdigest())
        payload = "\n".join((JOB, str(code), o, str(od), e, str(ed))).encode("ascii")
        compact = dict(job=JOB, exit=code, o=o, od=od, e=e, ed=ed, h=encoded(sha256(payload).digest()))
        before, after = size(legacy), size(compact)
        # Keys, punctuation, job ID and digests take 260 legacy or 111 compact bytes.
        # Each stream is padded independently to a multiple of four Base64 characters.
        digits = sum(len(str(n)) for n in (code, od, ed))
        streams = sum(4 * ((len(data) + 2) // 3) for data in (out, err))
        expected = (260 + digits + streams, 111 + digits + streams)
        if (before, after) != expected:
            raise ValueError(f"{name}: expected {expected} bytes, got {(before, after)}")
        report[name] = dict(stdout_bytes=len(out), stderr_bytes=len(err),
                            stdout_dropped=od, stderr_dropped=ed,
                            legacy_bytes=before, compact_bytes=after, saved_bytes=before - after)
    return {"cases": report}


if __name__ == "__main__":
    print(json.dumps(compare(), separators=(",", ":")))
