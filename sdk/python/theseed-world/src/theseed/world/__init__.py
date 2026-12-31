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

from .pack import PackZonesError, pack_of_zone, pack_world_id, zone_id_of, zones_of_pack
from .state import (LAST_REPLY_CHARS, OPENING_CHARS, SNAPSHOT_KEYS, SNAPSHOT_VERSION, WEATHER_SLOT_MIN, WeatherPace, World,
                    canonical_speaker, extract_places, npc_gates, opening_paragraph, opening_text, phase_at, places_named,
                    routine_now, speakable, weather_for_slot, world_key, world_layer_pairs, player_layer_pairs,
                    ref_scopes_of, zones_meant)

__all__ = ["LAST_REPLY_CHARS", "OPENING_CHARS", "SNAPSHOT_KEYS", "SNAPSHOT_VERSION", "WEATHER_SLOT_MIN", "PackZonesError", "WeatherPace", "World",
           "canonical_speaker", "extract_places", "npc_gates", "opening_paragraph", "opening_text", "pack_of_zone", "pack_world_id",
           "phase_at", "places_named", "routine_now", "speakable", "weather_for_slot", "world_key", "world_layer_pairs",
           "player_layer_pairs", "ref_scopes_of", "zone_id_of", "zones_meant", "zones_of_pack"]
