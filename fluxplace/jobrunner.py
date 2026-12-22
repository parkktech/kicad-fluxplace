"""Record pipeline completion even if the MCP client disconnects."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def publish(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


def main():
    work = Path.cwd()
    # The inherited descriptor holds the project lease until the pipeline exits.
    lease = int(sys.argv[1])
    start = time.monotonic()
    code = subprocess.call(sys.argv[2:], pass_fds=(lease,), stdin=subprocess.DEVNULL)
    publish(work / "exit.json", {"exit": code, "runtime_s": round(time.monotonic() - start, 6)})
    return code


if __name__ == "__main__":
    sys.exit(main())
