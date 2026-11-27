"""Trusted pre-exec sandbox launcher. Invoked only by sandbox.py."""

import ctypes as c
import errno
import math
import os
import platform
import resource
import signal
import sys


libc = c.CDLL(None, use_errno=True)
sec = c.CDLL("libseccomp.so.2", use_errno=True)
sec.seccomp_init.argtypes = [c.c_uint32]
sec.seccomp_init.restype = c.c_void_p
sec.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
sec.seccomp_rule_add_array.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint, c.c_void_p]
sec.seccomp_load.argtypes = [c.c_void_p]


def checked(result, operation):
    if result < 0:
        error = c.get_errno()
        raise RuntimeError(f"{operation} failed ({result}, errno {error})")
    return result


def filesystem(compile_mode, executable, script):
    if platform.machine() != "x86_64":
        raise RuntimeError("unsupported syscall architecture")
    # ABI 6 introduced restrictions on signals and abstract UNIX sockets.
    if checked(libc.syscall(444, 0, 0, 1), "landlock ABI") < 6:
        raise RuntimeError("Landlock ABI 6 required")
    all_fs = (1 << 16) - 1
    read, listing, execute, write = 4, 8, 1, 2
    attrs = (c.c_uint64 * 3)(all_fs, 3, 3)
    ruleset = checked(libc.syscall(444, c.byref(attrs), c.sizeof(attrs), 0), "ruleset")

    class PathBeneath(c.Structure):
        _pack_ = 1
        _fields_ = [("rights", c.c_uint64), ("parent", c.c_int32)]

    def grant(path, rights):
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        try:
            rule = PathBeneath(rights, fd)
            checked(libc.syscall(445, ruleset, 1, c.byref(rule), 0), "add rule " + path)
        finally:
            os.close(fd)

    grant("/usr/lib", read | listing)
    grant("/lib64/ld-linux-x86-64.so.2", read | execute)
    grant("/etc/ld.so.cache", read)
    grant("/dev/null", read | write)
    grant("/dev/urandom", read)
    grant(executable, read | execute)
    if compile_mode:
        grant("/usr/include", read | listing)
        grant("/usr/lib/gcc", read | listing)
        grant("/usr/libexec/gcc", read | listing | execute)
        for tool in ("/usr/bin/as", "/usr/bin/ld"):
            grant(tool, read | execute)
        # Only compiler scratch may receive regular files.
        grant(".", read | write | listing | (1 << 5) | (1 << 8) | (1 << 14))
    else:
        grant(".", listing)
        if script is not None:
            grant(script, read)
    checked(libc.syscall(446, ruleset, 0), "restrict self")
    os.close(ruleset)


class Comparison(c.Structure):
    _fields_ = [("arg", c.c_uint), ("op", c.c_uint), ("a", c.c_uint64), ("b", c.c_uint64)]


def syscalls(compile_mode):
    allow, err = 0x7fff0000, 0x00050000
    ctx = sec.seccomp_init(err | errno.EPERM)
    if not ctx:
        raise RuntimeError("seccomp_init failed")

    def rule(name, action=allow, conditions=()):
        number = sec.seccomp_syscall_resolve_name(name.encode())
        if number < 0:
            raise RuntimeError("unknown syscall " + name)
        args = (Comparison * len(conditions))(*conditions)
        checked(sec.seccomp_rule_add_array(ctx, action, number, len(args), args), "rule " + name)

    for name in """
        read write readv writev pread64 pwrite64 close close_range lseek
        open openat newfstatat fstat stat lstat statx access faccessat faccessat2
        getdents64 readlink readlinkat getcwd chdir
        mmap mremap mprotect munmap brk madvise arch_prctl
        getpid getppid gettid getuid geteuid getgid getegid
        set_tid_address set_robust_list rseq futex sched_yield sched_getaffinity
        rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack
        getrandom uname sysinfo clock_gettime clock_getres gettimeofday time
        nanosleep clock_nanosleep getrusage times getrlimit
        poll ppoll select pselect6 dup dup2 dup3
        execve exit exit_group restart_syscall
    """.split():
        rule(name)
    # CPython uses FIOCLEX to mark its script fd close-on-exec.
    rule("ioctl", conditions=[Comparison(1, 4, 0x5451, 0)])
    # Safe fd operations used by Python and GCC, excluding asynchronous signals and locks.
    for cmd in (0, 1, 2, 3, 1030):
        rule("fcntl", conditions=[Comparison(1, 4, cmd, 0)])
    # Only inspect our own limits. Never permit changing another process's limits.
    rule("prlimit64", conditions=[Comparison(0, 4, 0, 0), Comparison(2, 4, 0, 0)])
    if compile_mode:
        for name in ("pipe", "pipe2", "fork", "vfork", "wait4", "waitid",
                     "unlink", "unlinkat", "rename", "renameat", "ftruncate", "umask"):
            rule(name)
        rule("clone3", err | errno.ENOSYS)
        for flags in (17, 0x4100 | 17):
            rule("clone", conditions=[Comparison(0, 4, flags, 0)])
    checked(sec.seccomp_load(ctx), "seccomp_load")


def main():
    mode, seconds, memory_mb, output_bytes, executable, *arguments = sys.argv[1:]
    contest_limits = mode in ("contest-binary", "contest-python")
    if contest_limits:
        mode = mode.removeprefix("contest-")
    if mode not in ("compile", "python", "binary"):
        raise ValueError("bad mode")
    limits = {
        resource.RLIMIT_AS: int(memory_mb) * 1024**2,
        resource.RLIMIT_CPU: max(1, math.ceil(float(seconds))),
        resource.RLIMIT_CORE: 0,
        resource.RLIMIT_FSIZE: int(output_bytes) + 1,
        resource.RLIMIT_NOFILE: 64,
    }
    if contest_limits:
        # MemoryMax enforces resident usage for the entire cgroup. Leave room
        # for mappings and stack growth so the kernel can report a real OOM.
        address_limit = (int(memory_mb) * 2 + 64) * 1024**2
        limits[resource.RLIMIT_AS] = address_limit
        limits[resource.RLIMIT_STACK] = address_limit
    for key, limit in limits.items():
        hard = limit + 1 if key == resource.RLIMIT_CPU else limit
        resource.setrlimit(key, (limit, hard))
    checked(libc.prctl(38, 1, 0, 0, 0), "no_new_privs")
    filesystem(mode == "compile", executable, arguments[-1] if mode == "python" else None)
    env = {"PATH": "/usr/bin", "LANG": "C", "LC_ALL": "C", "TMPDIR": os.getcwd()}
    if contest_limits and not float(seconds).is_integer():
        signal.signal(signal.SIGPROF, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_PROF, float(seconds))
    syscalls(mode == "compile")
    os.write(2, b"dev-sandbox-ready\n")
    os.execve(executable, [executable, *arguments], env)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        os.write(2, ("dev-sandbox-setup: " + str(exc) + "\n").encode())
        sys.exit(125)
