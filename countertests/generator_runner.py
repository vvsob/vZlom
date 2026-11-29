"""Resource limits for a model-generated stdin producer, launched under sandbox-exec."""

import resource
import runpy
import sys


def main():
    output_limit = int(sys.argv[2])
    memory_limit = 512 * 1024 * 1024
    limits = (
        (resource.RLIMIT_CPU, 10),
        (resource.RLIMIT_AS, memory_limit),
        (resource.RLIMIT_FSIZE, output_limit + 1),
        (resource.RLIMIT_NOFILE, 32),
        (resource.RLIMIT_CORE, 0),
    )
    for kind, limit in limits:
        _, hard_limit = resource.getrlimit(kind)
        cap = limit if hard_limit == resource.RLIM_INFINITY else min(limit, hard_limit)
        try:
            resource.setrlimit(kind, (cap, cap))
        except ValueError:
            if kind != resource.RLIMIT_AS:
                raise
            # macOS rejects RLIMIT_AS; the parent monitors resident memory.
    runpy.run_path(sys.argv[1], run_name="__main__")


if __name__ == "__main__":
    main()
