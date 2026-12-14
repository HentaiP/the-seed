"""The Seed SDK world state, built from a validated zone.

    world = World(zone, seed=0, start_minute=0)
    world.advance(5)
    world.phase(), world.weather(), world.temperature(), world.settable_flags()
    saved = world.snapshot()                     # plain JSON data: minute, seed, flags, last reply, world and zone id
    World(zone).restore(saved)                   # the same state again (ValueError for a snapshot that does not fit)

The clock and its cycles, temperature, seeded weather (the same seed and minute give the same weather), the flag rules
and their gatekeeping (`check_flags`, `commit_flags`, mutual exclusion), which NPCs may appear (`speakable`), their
routines and the places the zone names. `snapshot()` holds only what the engine decided; everything else follows from it
and the zone, so a restored world shows the same phase, weather, temperature and cast.
"""

from .state import (LAST_REPLY_CHARS, SNAPSHOT_KEYS, SNAPSHOT_VERSION, WEATHER_SLOT_MIN, World, canonical_speaker,
                    extract_places, npc_gates, phase_at, routine_now, speakable, weather_for_slot)

__all__ = ["LAST_REPLY_CHARS", "SNAPSHOT_KEYS", "SNAPSHOT_VERSION", "WEATHER_SLOT_MIN", "World", "canonical_speaker",
           "extract_places", "npc_gates", "phase_at", "routine_now", "speakable", "weather_for_slot"]
