"""Execution scopes: what one benchmark execution covers, and what its results folder is called.

A scope is one *execution* of the worker-count sweep:

* ``full_catalog``     - every selected stream together (or the explicit stream list, "custom").
* ``stream_by_stream`` - one work unit alone: a stream plus the child streams the tap emits through it.

Every scope (and every iteration of it) gets its own folder, its own raw logs and its own reports. The default
(full catalog, all selected streams, one iteration) keeps the plain ``<tap>/`` folder of earlier versions; every
other scope is named ``<tap>__<mode>__<scope>[__iter<k>]`` so the folder name alone says what it contains.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from catalog_utils import StreamPlan, WorkUnit

FULL_CATALOG = "full_catalog"
STREAM_BY_STREAM = "stream_by_stream"
CATALOG_SCOPE = "catalog"      # scope name of a full-catalog execution over all selected streams
CUSTOM_SCOPE = "custom"        # scope name of a full-catalog execution over an explicit stream list


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-")[:80] or "unnamed"


@dataclass(frozen=True)
class ExecutionScope:
    mode: str = FULL_CATALOG
    name: str = CATALOG_SCOPE            # "catalog", "custom" or the stream (work unit) id
    iteration: int = 1
    iterations_total: int = 1

    @property
    def is_default(self) -> bool:
        return self.mode == FULL_CATALOG and self.name == CATALOG_SCOPE and self.iterations_total == 1

    def folder(self, tap: str) -> str:
        """Folder name below the run folder (and below logs/<tap>/<run>/ without the tap prefix)."""
        if self.is_default:
            return tap
        parts = [tap, self.mode, _safe(self.name)]
        if self.iterations_total > 1:
            parts.append("iter%d" % self.iteration)
        return "__".join(parts)

    def log_suffix(self, tap: str) -> str:
        folder = self.folder(tap)
        return "" if folder == tap else folder[len(tap) + 2:]

    def label(self, tap: str) -> str:
        """Short human name used in reports, e.g. ``tap-jira [stream_by_stream: users, run 2/3]``."""
        if self.is_default:
            return tap
        extra = ", run %d/%d" % (self.iteration, self.iterations_total) if self.iterations_total > 1 else ""
        return "%s [%s: %s%s]" % (tap, self.mode, self.name, extra)


def single_unit_plan(plan: StreamPlan, unit: WorkUnit) -> StreamPlan:
    """A plan that contains only ``unit`` (re-indexed), for a stream-by-stream execution."""
    alone = dataclasses.replace(unit, index=0, catalog_path="")
    return StreamPlan(
        total_catalog_streams=plan.total_catalog_streams, selected_streams=list(unit.selected), excluded_streams=[],
        filtered_streams=[], units=[alone], limited=False,
        detached_streams=[s for s in plan.detached_streams if s in unit.members], parents=plan.parents)


def build_scopes(mode: str, full_plan: Optional[StreamPlan], stream_plan: Optional[StreamPlan], custom: bool,
                 iterations: int) -> List[Tuple[ExecutionScope, StreamPlan]]:
    """Every execution of a session, in run order: iteration by iteration, full catalog first, then stream by stream.

    ``full_plan`` batches streams the way the registry says (streams_per_task); ``stream_plan`` was planned with one
    stream per process so every stream can be run alone."""
    base: List[Tuple[ExecutionScope, StreamPlan]] = []
    if mode in (FULL_CATALOG, "both") and full_plan is not None:
        base.append((ExecutionScope(FULL_CATALOG, CUSTOM_SCOPE if custom else CATALOG_SCOPE), full_plan))
    if mode in (STREAM_BY_STREAM, "both") and stream_plan is not None:
        for unit in stream_plan.units:
            base.append((ExecutionScope(STREAM_BY_STREAM, unit.unit_id), single_unit_plan(stream_plan, unit)))
    return [(dataclasses.replace(scope, iteration=number, iterations_total=iterations), plan)
            for number in range(1, iterations + 1) for scope, plan in base]
