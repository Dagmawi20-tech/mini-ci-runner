"""Match the daemon socket group, then drop root before starting the worker."""

import os
import runpy

if __name__ == "__main__":
    os.setgroups([os.stat("/var/run/docker.sock").st_gid])
    os.setgid(10001)
    os.setuid(10001)
    os.environ["HOME"] = "/tmp"
    runpy.run_module("runner.worker", run_name="__main__")
