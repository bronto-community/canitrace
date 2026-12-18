"""Measure many cases, a few at once (``python -m canitrace.measure --jobs N``).

A case is one subject, layer and scenario: one ``measure`` call with all its repeats, which stay
in order inside it. Cases are planned in one fixed order, the order a serial run measures them
in, and their outcomes are reported in that order whatever order they finish in.

What cases running at once could share, and why they do not collide:

- Docker networks and containers are named after the run id, a fresh UUID per repeat
  (``canitrace-<run_id>``, ``...-mock``, ``...-collector``, ``...-subject``, ``...-obi``), and
  every run has its own mock and collector on its own internal network. Nothing publishes a
  host port; the policy refuses ``--publish`` (ADR-0012).
- Output goes to the case's own measurement directory, one run directory per repeat, and
  temporary files to fresh temporary directories.
- The leftover sweep before each run spares runs whose owner process is alive; parallel cases
  are threads of one process, so they never sweep each other.
- Images: a subject image is shared by the cases of its subject and layer (and OBI's by L0's),
  the mock, collector and OBI images by all. Each tag is built or pulled under its own lock
  (``runner.execute.IMAGE_LOCKS``): the first case makes it, the others find it.
- OBI: its sidecar joins the subject's PID namespace with eBPF capabilities, not the host's,
  but its probes are kernel-wide and it waits for the subject behind a timed gate. OBI cases run
  one at a time (``Case.group``), next to cases of other layers; they are started first, since
  they take longest and cannot overlap each other.
"""

from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass

from canitrace.catalogue import Subject
from canitrace.runner import obi

MAX_JOBS = 4
"""More cases at once than this overload a laptop's Docker VM and slow every run's timed steps."""
LAYER_ORDER = ("L0", "L1", "L2", "L3", "L3-auto", "OBI")


@dataclass(frozen=True)
class Case:
    subject: str
    layer: str
    scenario: str

    @property
    def group(self) -> str | None:
        """Cases of one group never run at the same time."""
        return obi.LAYER if self.layer == obi.LAYER else None

    def __str__(self) -> str:
        return f"{self.subject} {self.layer} {self.scenario}"


def _layer_key(layer: str) -> tuple[int, str]:
    return (LAYER_ORDER.index(layer) if layer in LAYER_ORDER else len(LAYER_ORDER), layer)


def plan_cases(
    subjects: Iterable[Subject],
    layers: Sequence[str] | None = None,
    scenarios: Sequence[str] | None = None,
) -> tuple[list[Case], list[str]]:
    """Every case of ``subjects``, limited to ``layers`` and ``scenarios`` when given, in the
    order a serial run measures them: subjects as given, layers in ``LAYER_ORDER``, scenarios as
    the subject lists them. Also returns why a requested layer or scenario is left out of a
    subject: it lacks the layer, skips the scenario or does not drive it."""
    cases: list[Case] = []
    notes: list[str] = []
    seen: set[str] = set()
    for subject in subjects:
        if subject.id in seen:
            continue
        seen.add(subject.id)
        wanted_layers = sorted(subject.layers, key=_layer_key)
        if layers is not None:
            for layer in dict.fromkeys(layers):
                if layer not in subject.layers:
                    notes.append(f"{subject.id} has no layer {layer}")
            wanted_layers = [layer for layer in wanted_layers if layer in layers]
        wanted_scenarios = list(subject.scenarios)
        if scenarios is not None:
            for scenario in dict.fromkeys(scenarios):
                if scenario in subject.skipped:
                    notes.append(
                        f"{subject.id} skips scenario {scenario}: {subject.skipped[scenario]}"
                    )
                elif scenario not in subject.scenarios:
                    notes.append(f"{subject.id} does not drive scenario {scenario}")
            wanted_scenarios = [s for s in wanted_scenarios if s in scenarios]
        cases += [
            Case(subject.id, layer, scenario)
            for layer in wanted_layers
            for scenario in wanted_scenarios
        ]
    return cases, notes


@dataclass(frozen=True)
class Done[T]:
    """How a case ended: with a value, or with the exception it raised."""

    case: Case
    value: T | None = None
    error: BaseException | None = None


def next_case(pending: Sequence[Case], busy_groups: Iterable[str]) -> Case | None:
    """The case to start next: the first pending one of a group that is free, preferring a
    grouped case (its group's cases cannot overlap, so they go first), or None."""
    busy = set(busy_groups)
    startable = [case for case in pending if case.group is None or case.group not in busy]
    grouped = [case for case in startable if case.group is not None]
    return (grouped or startable or [None])[0]


def run_cases[T](
    cases: Sequence[Case],
    work: Callable[[Case], T],
    *,
    jobs: int,
    report: Callable[[int, Done[T]], None],
    on_interrupt: Callable[[], None] = lambda: None,
) -> list[Done[T]]:
    """Run ``work`` for every case, at most ``jobs`` at once and never two of one group.

    ``report`` is called in the calling thread with the position and outcome of each case, in
    the order of ``cases``, as soon as that case and every case before it are done. With one job
    everything runs in the calling thread, in order. On KeyboardInterrupt no further case starts,
    ``on_interrupt`` is called (to stop what the running cases are waiting for), the running
    cases are waited for, and the interrupt is raised again.
    """
    if not 1 <= jobs <= MAX_JOBS:
        raise ValueError(f"jobs must be from 1 to {MAX_JOBS}")
    outcomes: dict[int, Done[T]] = {}
    reported = 0

    def finish(position: int, done: Done[T]) -> None:
        nonlocal reported
        outcomes[position] = done
        while reported in outcomes:
            report(reported, outcomes[reported])
            reported += 1

    if jobs == 1:
        for position, case in enumerate(cases):
            finish(position, _attempt(work, case))
        return [outcomes[i] for i in range(len(cases))]

    pending = list(range(len(cases)))
    running: dict[Future[Done[T]], int] = {}
    with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="canitrace-measure") as pool:
        try:
            while pending or running:
                while len(running) < jobs:
                    busy = [cases[i].group for i in running.values()]
                    case = next_case([cases[i] for i in pending], [g for g in busy if g])
                    if case is None:
                        break
                    position = next(i for i in pending if cases[i] is case)
                    pending.remove(position)
                    running[pool.submit(_attempt, work, case)] = position
                finished, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    finish(running.pop(future), future.result())
        except KeyboardInterrupt:
            on_interrupt()
            wait(running)
            raise
    return [outcomes[i] for i in range(len(cases))]


def _attempt[T](work: Callable[[Case], T], case: Case) -> Done[T]:
    try:
        return Done(case, value=work(case))
    except KeyboardInterrupt:
        raise
    except Exception as error:
        return Done(case, error=error)
