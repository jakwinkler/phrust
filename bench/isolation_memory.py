"""Linux process-tree measurements for the isolation benchmark, in KiB.

Use sample(server.pid, expected_children=32) after warmup and before traffic.
For FPM plus nginx, pass kind="fpm", extra_roots={nginx.pid: "nginx"}.
Roots must be actual server masters, not a shell or container init process.

Each sample is two censuses around a single pass over smaps_rollup. "expected"
counts PIDs found at the start, including those that disappeared before a
rollup could be read. "sampled" counts identity-checked measurements. A
complete pass has unchanged observed membership, all rollups, and (if given)
the expected primary worker count. Processes entirely between censuses can
still escape observation. Do not compare partial PSS totals as full trees.
USS sums Private_Clean and Private_Dirty. PSS apportions shared pages across
all processes mapping them. Summed RSS counts each mapping separately.

"cpu_ticks" sums live and waited-for CPU at the opening census. Waited CPU
is charged to the process which reaped the child. Prefer CPU deltas from a
dedicated server cgroup under churn. Tick rounding and concurrent exit/reap
can distort procfs deltas. The time budget is checked between procfs reads.
"""

from collections import Counter, deque
from dataclasses import dataclass
import math
import os
import time


ROLES = {
    "phrust": ("master", "zygote", "child"),
    "fpm": ("fpm_master", "fpm_worker"),
    "nginx": ("nginx_master", "nginx_worker"),
}
MEMORY = ("pss_kib", "uss_kib", "rss_kib", "swap_pss_kib")
FIELDS = (b"Pss:", b"Private_Clean:", b"Private_Dirty:", b"Rss:", b"SwapPss:")


@dataclass(frozen=True)
class _Stat:
    parent: int
    start: int
    threads: int
    cpu: int
    waited: int


def _read(path):
    with open(path, "rb") as source:
        return source.read()


def _stat(pid):
    # The comm field can contain both spaces and closing parentheses.
    stat = _read(f"/proc/{pid}/stat").rsplit(b") ", 1)[-1].split()
    if stat[0] in (b"Z", b"X"):
        raise ProcessLookupError
    return _Stat(int(stat[1]), int(stat[19]), int(stat[17]),
                 int(stat[11]) + int(stat[12]), int(stat[13]) + int(stat[14]))


def _rollup(pid):
    fields = {}
    for line in _read(f"/proc/{pid}/smaps_rollup").splitlines():
        key, *rest = line.split()
        if key in FIELDS:
            value, unit = rest
            if unit != b"kB":
                raise ValueError("unexpected smaps_rollup unit")
            fields[key] = int(value)
    return (fields[b"Pss:"], fields[b"Private_Clean:"] + fields[b"Private_Dirty:"],
            fields[b"Rss:"], fields[b"SwapPss:"])


def _problem(exc):
    if isinstance(exc, (ProcessLookupError, FileNotFoundError)):
        return "vanished_or_unavailable"
    if isinstance(exc, PermissionError):
        return "permission_denied"
    return "read_error"


def _census(roots, deadline, errors):
    # Read every thread's list: a supervisor thread can own a replacement
    # zygote. This avoids scanning unrelated processes in the PID namespace.
    todo = deque((pid, None, pid, 0) for pid in roots)
    seen = {}
    while todo:
        if time.monotonic() >= deadline:
            errors["budget"] += 1
            break
        pid, parent, root, depth = todo.popleft()
        if pid in seen:
            errors["duplicate_pid"] += 1
            continue
        roles = ROLES[roots[root]]
        role = roles[depth] if depth < len(roles) else "other"
        seen[pid] = (role, root, None)
        try:
            stat = _stat(pid)
            if parent is not None and stat.parent != parent:
                errors["changed_parent"] += 1
                continue
            seen[pid] = (role, root, stat)
            tasks = f"/proc/{pid}/task"
            tids = (pid,) if stat.threads == 1 else os.listdir(tasks)
            for tid in tids:
                if time.monotonic() >= deadline:
                    errors["budget"] += 1
                    return seen
                children = _read(f"{tasks}/{tid}/children").split()
                todo.extend((int(child), pid, root, depth + 1) for child in children)
        except (OSError, ValueError, IndexError) as exc:
            errors[_problem(exc)] += 1
    return seen


def _identities(tree):
    return {(pid, stat.start) for pid, (_, _, stat) in tree.items() if stat}


def _children(tree, root, kind):
    return sorted([pid, stat.start] for pid, (role, owner, stat) in tree.items()
                  if stat and owner == root and role == ROLES[kind][-1])


def sample(root_pid: int, *, kind="phrust", extra_roots=None,
           expected_children=None, budget_ms=300, include_processes=False) -> dict:
    """Read one tree and any distinct extra masters. Returns JSON-safe data.

    children contains primary PHP worker [PID, starttime in ticks] pairs at
    opening. Use it with complete and expected_children to verify stable warm
    baselines. Roles include zero counts for known but absent process types.
    Set include_processes to retain each verified rollup by integer PID.
    Check complete before grouping children by their parent zygote.
    """
    if not math.isfinite(budget_ms) or budget_ms <= 0:
        raise ValueError("budget_ms must be positive and finite")
    if expected_children is not None and expected_children < 0:
        raise ValueError("expected_children must be nonnegative")
    if extra_roots and root_pid in extra_roots:
        raise ValueError("duplicate root")
    roots = {root_pid: kind, **(extra_roots or {})}
    if any(not isinstance(pid, int) or pid <= 0 or mode not in ROLES
           for pid, mode in roots.items()):
        raise ValueError("expected positive PIDs and phrust, fpm or nginx")
    start = time.monotonic()
    deadline = start + budget_ms / 1000
    errors = Counter()
    before = _census(roots, deadline, errors)
    keys = ("expected", "sampled", "cpu_ticks", "waited_ticks", *MEMORY)
    roles = {role: dict.fromkeys(keys, 0) for mode in roots.values() for role in ROLES[mode]}
    processes = {} if include_processes else None
    for pid, (role, _, stat) in before.items():
        if role not in roles:
            roles[role] = dict.fromkeys(keys, 0)
        row = roles[role]
        row["expected"] += 1
        if stat is None:
            continue
        row["cpu_ticks"] += stat.cpu + stat.waited
        row["waited_ticks"] += stat.waited
        if time.monotonic() >= deadline:
            errors["budget"] += 1
            continue
        try:
            values = _rollup(pid)
            current = _stat(pid)
            if current.start != stat.start or current.parent != stat.parent:
                errors["changed_identity"] += 1
                continue
        except (OSError, ValueError, KeyError, IndexError) as exc:
            errors[_problem(exc)] += 1
            continue
        row["sampled"] += 1
        if processes is not None:
            processes[pid] = {"parent": stat.parent, "start": stat.start, "role": role,
                              **dict(zip(MEMORY, values))}
        for key, value in zip(MEMORY, values):
            row[key] += value

    after = _census(roots, deadline, errors)
    elapsed = time.monotonic() - start
    totals = {key: sum(row[key] for row in roles.values()) for key in keys}
    children = _children(before, root_pid, kind)
    final_children = _children(after, root_pid, kind)
    opening, closing = _identities(before), _identities(after)
    if expected_children is not None and (
        len(children) != expected_children or len(final_children) != expected_children
    ):
        errors["slot_count"] += 1
    timed_out = elapsed * 1000 >= budget_ms
    complete = (not errors and not timed_out and opening == closing
                and totals["sampled"] == totals["expected"])
    result = {
        **totals, "duration_ms": round(elapsed * 1000, 3),
        "complete": complete, "timed_out": timed_out,
        "clock_ticks_per_second": os.sysconf("SC_CLK_TCK"),
        "roles": roles, "children": children, "errors": dict(errors),
        "departed": None if timed_out else len(opening - closing),
        "arrived": None if timed_out else len(closing - opening),
    }
    if processes is not None:
        result["processes"] = processes
    return result
