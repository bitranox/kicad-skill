"""What a KiCad jobset (``.kicad_jobset``) will do beyond writing outputs, read before it runs.

A jobset is JSON: a list of jobs, each with a ``type`` such as ``pcb_export_gerbers`` and its
``settings``, and a list of outputs (folders or archives). Two kinds of job do more than write
generated files: a ``pcb_drc`` job with ``save_board`` set writes the board itself (after a zone
refill), and a ``special_execute`` job runs a command line of the jobset author's choosing. The
first must go through the write guard; the second cannot be guarded and is reported.

Example:
    >>> text = '{"jobs": [{"type": "pcb_drc", "settings": {"refill_zones": true, "save_board": true}}]}'
    >>> effects = jobset_effects(text)
    >>> effects.saves_board, effects.runs_commands, effects.job_types
    (True, False, ('pcb_drc',))
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

__all__ = ["JobsetEffects", "JobsetError", "jobset_effects"]

#: The job that writes the board when its ``save_board`` setting is true.
SAVING_JOB = "pcb_drc"

#: The job that runs a command line from the jobset.
EXECUTING_JOB = "special_execute"


class JobsetError(ValueError):
    """The text is not a KiCad jobset; the message says why."""


class _Job(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    type: str
    settings: dict[str, JsonValue] = {}


class _Jobset(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    jobs: tuple[_Job, ...] = ()


class JobsetEffects(BaseModel, frozen=True):
    """What running a jobset does besides writing its outputs.

    Attributes:
        job_types: every job's type, in order.
        saves_board: a DRC job saves the board file.
        runs_commands: a job runs a command line from the jobset.
    """

    job_types: tuple[str, ...]
    saves_board: bool
    runs_commands: bool


def jobset_effects(text: str) -> JobsetEffects:
    """Read the jobset ``text`` and say which of its jobs write a design file or run commands.

    Raises:
        JobsetError: the text is not JSON of a jobset's shape.
    """
    try:
        jobset = _Jobset.model_validate_json(text)
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in error.errors())
        raise JobsetError(f"not a KiCad jobset: {problems}") from None
    return JobsetEffects(
        job_types=tuple(job.type for job in jobset.jobs),
        saves_board=any(job.type == SAVING_JOB and job.settings.get("save_board") is True for job in jobset.jobs),
        runs_commands=any(job.type == EXECUTING_JOB for job in jobset.jobs),
    )
