"""The Seed SDK world state, built from a validated zone.

    world = World(zone, seed=0, start_minute=0)
    world.advance(5)
    world.phase(), world.weather(), world.temperature(), world.settable_flags()

The clock and its cycles, temperature, seeded weather (the same seed and minute give the same weather), the flag rules
and their gatekeeping (`check_flags`, `commit_flags`, mutual exclusion), which NPCs may appear (`speakable`), their
routines and the places the zone names. `World.snapshot()` and `restore()` are reserved for the save format and raise
NotImplementedError for now.
"""

from .state import (WEATHER_SLOT_MIN, World, canonical_speaker, extract_places, npc_gates, phase_at, routine_now,
                    speakable, weather_for_slot)

__all__ = ["WEATHER_SLOT_MIN", "World", "canonical_speaker", "extract_places", "npc_gates", "phase_at", "routine_now",
           "speakable", "weather_for_slot"]
