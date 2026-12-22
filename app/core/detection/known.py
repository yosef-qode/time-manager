"""Every process a known game runs, so one rule can cover the whole game.

The detectors already know the full set: League of Legends is a launcher
(`LeagueClientUx.exe`, `LeagueClient.exe`, `RiotClientServices.exe`) plus the
match process (`League of Legends.exe`). Until now that set was only used to
route a running process to a detector, so a rule made against the client
covered the client alone and the match process slipped past it.
"""

from __future__ import annotations

__all__ = ["known_executables_for"]


def _detector_classes() -> tuple[type, ...]:
    from app.core.detection.games import (LeagueOfLegendsDetector, RepoDetector,
                                          TftDetector, ValorantDetector)

    return (LeagueOfLegendsDetector, TftDetector, ValorantDetector, RepoDetector)


def known_executables_for(executable: str) -> tuple[str, ...]:
    """The detector's whole process set when `executable` belongs to it.

    Empty when nothing knows the name, which is the answer for any ordinary
    application: those rules keep exactly what he typed.
    """
    wanted = str(executable or "").strip().lower()
    if not wanted:
        return ()
    for detector in _detector_classes():
        known = tuple(str(item) for item in
                      (getattr(detector, "known_executables", ()) or ()))
        if wanted in {item.lower() for item in known}:
            return known
    return ()
