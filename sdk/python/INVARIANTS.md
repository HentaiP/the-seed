# Invariants

Each rule below is stated once, enforced at one place in the code (its choke point), and held by a test that checks
it over a table of cases rather than one example. A change that breaks a rule fails that test; a new code path that
could break one must go through its choke point.

## Model credentials and destinations (`seed play`)

- **A key or a header goes only to the host it was bound to.** With a models file, the key variable and the headers
  the file gives a capability go only to the host (scheme, host, port) the file itself gives that capability (its own
  endpoint or base_url, else the top-level base_url), and only when its requests end up there (an option naming
  another path on that host keeps them, unless `--api-key-env` names another key for it). Any other host (from an
  option, from SEED_LLM_BASE_URL, or of a capability the file gives none) takes no header of the file and only the key
  `--api-key-env` names, which binds only hosts an option or the environment gives, or the one key the file gives that
  very host; otherwise `seed play` stops. Without a models file there is nothing of a file to bind. Enforced at:
  `theseed.cli.runtime._bind_keys`. Held by: `sdk/python/tests/test_cli_models.py`
  `KeyRuleTests.test_the_rule_for_every_capability_host_and_key` (160 cases: five capabilities, four ways the file
  gives a host, four places the final host comes from, with and without `--api-key-env`) and
  `KeyRuleCaseTests.test_the_cases` (13 cases).
- **Where the models file sends requests is exactly what it says.** Every base_url and endpoint the file gives is an
  http(s) URL with a host (null is not one), every api_key_env a SEED_<NAME> variable, before any option or the
  environment is put together with it, whatever the options say. Enforced at:
  `theseed.cli.runtime.check_models_file` (URLs through `theseed.llm.client.check_endpoint_url`, the check `Endpoint`
  makes too). Held by: `ModelsFileTests.test_a_file_destination_that_is_not_a_url_is_refused_whatever_the_options`
  (11 files, each with and without options).
- **An option for a capability's destination replaces what the file says about it, as one operation.** A base URL
  option replaces the file's whole endpoint and `via: text`, an endpoint option the file's base_url and `via: text`,
  `--decision-model` the file's `via: text`; options that contradict each other are refused together; the key rule
  above is applied to where the requests end up after this. Enforced at: `theseed.cli.runtime._put_together`. Held
  by: `DestinationTests.test_an_option_replaces_the_files_destination_of_its_capability` (7 cases) and
  `DestinationTests.test_options_that_contradict_each_other_stop_seed_play` (5 cases).

## Model replies (`theseed.llm`, `theseed.session`)

- **A response is read whole by one strict decoder.** Every model response, the HTTP body and the reply text inside a
  completion alike, goes through one decoder that refuses a key repeated anywhere and reads an integer of more than 64
  digits as a value no field takes. A repeated key reaches the engine as DuplicateKeyError, which voids the turn
  without a retry, so no copy of a repeated field can hide a proposal the gatekeeper would refuse. Enforced at:
  `theseed.llm.replies.decode_strict` (through `theseed.llm.client.decode_json_response` for the body and
  `parse_model_json` for the reply). Held by: `sdk/python/tests/test_session.py`
  `SessionTests.test_a_completion_that_repeats_a_field_is_refused_as_it_is_whatever_the_field` (6 forms for the planner
  and the writer with and without a plan: 18 cases, through the real adapter) and `sdk/python/tests/test_llm.py`
  `ResponseTests.test_one_strict_decoder_reads_the_envelope_and_the_reply` (9 completions, plus the embedding and
  decision adapters).
- **What the model client raises quotes nothing of the response or the endpoint.** No key the response repeated, no
  text it could not decode (a JSONDecodeError's `doc` is empty), no URL (an HTTPError holds its status alone), and no
  exception chained to it; only the gatekeeper's `candidate` object is kept, for judging. Enforced at: the one place
  each is made: `theseed.llm.replies._pairs_hook` and `_not_json`, `theseed.llm.client.decode_json_response` and
  `_settled_error`. Held by: `ResponseTests.test_a_public_exception_carries_nothing_of_the_response_or_the_endpoint`
  (8 cases) and `ResponseTests.test_an_error_status_holds_its_status_alone` (2 cases).
- **A model request takes at most its timeout, however slowly the answer comes.** The timeout of an `Endpoint` (the
  client of every adapter) is one deadline for the whole request, set when its connection is opened: connecting (to
  each address the host resolves to, in turn, each given only what is left of it, never a whole timeout of its own),
  the TLS handshake of an HTTPS endpoint (only what is left once connected), every send and every read of the status
  line, the headers and the body wait only for what is left of it, so an endpoint that answers a few bytes at a time,
  each well inside the timeout, or a host with several addresses that never answer, is cut off at the deadline (a
  TransportFailure saying TimeoutError and nothing else) instead of holding the turn for as many timeouts as it has
  pieces or addresses. Name resolution itself is the system's and is not cut short, but no address is tried once the
  deadline has passed. Enforced at: `theseed.llm.client._OneDeadline.do_open` (the HTTP and HTTPS handlers of every
  `Endpoint`'s opener), through `_TimedConnection` (`_connect_within`, and `_HandshakeWithin` for the handshake) and
  `_TimedReader.readinto`. Held by: `sdk/python/tests/test_llm_http.py`
  `NetworkRuleTests.test_a_request_ends_at_its_timeout_however_slowly_the_answer_comes` (7 slow answers: the status
  line, the headers, a body with a length, a chunked body, a body ended by the connection, through the client and two
  adapters; a slow connection followed by a request the endpoint never reads; and 2 answers within the timeout that
  still come whole), `NetworkRuleTests.test_a_request_ends_at_its_timeout_whatever_its_host_resolves_to` (3 hosts:
  three addresses that never answer, two and then one that does, one refused late and then one that never answers; and
  one whose first address answers) and
  `NetworkRuleTests.test_the_deadline_holds_over_tls_from_the_connection_to_the_last_byte` (an HTTPS endpoint with a
  self-signed certificate the openssl command makes for the test, skipped saying so without one: an answer at once, a
  slow connection and a handshake that never comes, an answer a byte at a time).

## Engine turns (`theseed.session`)

- **A name the gatekeeper would refuse voids the turn in any container.** Every name the planner's `on_stage` or the
  writer's `present` and dialogue speakers put on the stage is judged before the reply's shape, whatever container a
  malformed reply brings it in (a list, one value alone, one line object instead of an array, a list inside the list,
  a speaker given as a list): an unknown NPC, one who may not appear now, or (with a plan) one outside the validated
  stage voids the turn without a retry; an allowed name in a malformed container, like an NPC of the cast missing from
  `present`, is a format problem and retried. Enforced at: `theseed.session.gate.proposed_names`, which
  `Session._plan` and `Session._writer_cast_problem` read the names through. Held by: `sdk/python/tests/test_session.py`
  `SessionTests.test_a_writer_that_brings_someone_the_cast_does_not_allow_voids_the_turn_at_once` (15 cases, both
  modes, and the retried controls) and
  `SessionTests.test_a_planner_that_puts_someone_on_stage_who_may_not_appear_voids_the_turn_whatever_the_container`
  (5 cases and a retried control).
- **A proposal after text is judged too.** A reply whose start decodes to no object (text before it: prose, a code
  fence, a list number, a placeholder in braces), or to an empty object followed by other text, is read again from
  each brace in turn after its start, up to MAX_BRACES_TRIED (16) of them, for the gatekeeper only: the first object
  that holds something is the candidate (an empty object, a brace no object decodes from and a structure too deep to
  decode are passed over), judged before the reply's shape, so an illegal flag or a name the cast does not allow in it
  voids the turn without a retry (the planner, the writer with and without a plan), and the reply is still malformed,
  retried when the candidate is legal. Past the bound the reply is the plain decoding failure, retried like any other
  (each retry gatekept); each brace tried reads at most the rest of the reply. Enforced at:
  `theseed.llm.replies.parse_model_json` (through `_after_text`). Held by: `sdk/python/tests/test_session.py`
  `SessionTests.test_a_reply_with_text_before_its_object_is_judged_and_never_retried_for_what_it_proposes` (6 forms x
  5 calls, and the legal control of each form) and `sdk/python/tests/test_llm.py`
  `FakeTests.test_an_object_after_text_is_found_from_the_first_brace_and_judged` (7 forms, 4 replies with no object,
  one too deep) and `FakeTests.test_an_object_after_text_is_looked_for_from_each_brace_in_turn_up_to_its_bound` (8
  replies whose object is found, the last at the 16th brace; 3 whose object is not).

## The legacy command line (`seed_runtime.py`, `nexus_convert.py`)

- **The legacy command line prints what main printed.** Run with main's arguments against main's example pack, every
  entry point main has (`kernel/runtime/seed_runtime.py`: the dry run with and without a plan and with other options,
  the audit, a zone with errors, a missing zone, the usage, and the values of its old options it now refuses;
  `scripts/nexus_convert.py --test` and `--demo`) prints byte for byte what main printed, standard output and error
  and the exit status, except the deliberate differences of `tests/compat/EXCEPTIONS.md`, each applied as a rule with
  its reason: author text in a request as JSON values; the values of old options that main took and this tree refuses
  when the command starts, each with exit 2, nothing on standard output and its exact line (a negative start minute
  or minutes per turn, a temperature that is not finite, an extra body that is not a JSON object or sets a request
  field, a base URL with credentials, and playing without a text model or with a script that cannot be read, where
  main ended in a traceback); the usage listing the options added since. An exception that no longer changes anything
  fails too. Enforced at: the entry points themselves (`theseed.cli.runtime`, `theseed.session.prompts`,
  `theseed.pack.auditing`), held to fixtures captured from main. Held by: `tests/compat/run_compat.py` (26 cases with
  the two plays below, fixtures `tests/compat/main/` from the commit in `main/SOURCE`).
- **A play prints what main printed.** Played from a `--script` against a scripted model (a server of the runner on
  127.0.0.1 that answers the planner's and the writer's requests with the case's replies, in order: no request leaves
  the machine, and no proxy of the environment is used), `kernel/runtime/seed_runtime.py` prints byte for byte what
  main printed for the same actions and replies, with the planner and without it (`--no-plan`, with other options):
  every command (`/time`, `/npcs`, `/quests`, `/flags`, `/help`, `/wait`, `/look`, `/quit`), a flag set, a plan, a
  writer's flag and a flag left out refused, replies retried for their shape, for magic and for repeating the last
  turn, names given by alias, blank and padded script lines; and it asks the model for exactly the replies main asked
  for. The one difference is `service-failure-said-as-such` (a turn whose last attempt the model service failed says
  so, and a failed call is named by its kind and status), applied as a rule. Enforced at: `theseed.cli.runtime.play`
  and `handle_command`, with `theseed.session.engine` (`Session.act`, `TurnResult.render`) behind them. Held by:
  `tests/compat/run_compat.py` cases `play` (17 requests: 10 to the planner, 7 to the writer) and `play_no_plan` (9 to
  the writer), their fixtures captured from main against the same scripted model.

## Filesystem and reports (`theseed.fs`, `theseed.probe`, `theseed.mcp`)

- **A directory scan lists only the directory whose identity it verified.** Every `scan_beneath` lists exactly the
  directory whose identity (device and inode) was verified before and after the listing; a descriptor is used only
  when one was opened, and a pathname scan without a valid identity (a root that is deleted, is a link or cannot be
  looked at) raises OSError instead of reaching `os.scandir(None)`, the process working directory. Enforced at:
  `theseed.fs.access.scan_beneath` (the `held`/`fd` listing choice covers `PackRoot.listdir` and the exported helper).
  Held by: `sdk/python/tests/test_fs.py`
  `FallbackScanTests.test_a_deleted_root_raises_instead_of_listing_the_working_directory`,
  `test_a_root_that_became_a_link_raises_and_lists_neither_its_target_nor_the_working_directory`,
  `test_a_root_replaced_by_another_directory_lists_that_directory_and_never_the_working_directory`,
  `test_a_scan_never_hands_none_to_scandir` (a table of root states for PackRoot and path roots).
- **Report collision identity terminates at the first root with no existing parent.** `report_identity` stops climbing
  when a directory is its own parent (an unavailable drive or share, the POSIX root, a relative anchor) and raises
  `UnsafeReportPath` instead of splitting it forever. Enforced at: `theseed.fs.reports.report_identity`. Held by:
  `kernel/runtime/test_boundary_probe.py`
  `ReportWriteTests.test_collision_identity_stops_at_a_root_with_no_existing_ancestor` (a table of five directories
  under a bounded filesystem) and `sdk/python/tests/test_fs_windows.py`
  `ReportTests.test_report_identity_ends_at_an_unavailable_drive_or_share` (a real unavailable drive and share).
- **A report is fenced by the pack root's identity from when the pack was opened.** The trusted pack-root identity is
  captured from the open root and kept for the run: it is read from what the root holds (its descriptor, its handle on
  Windows, or on the fallback, which holds nothing, the identity it had when it was opened), never from what its path
  names when the fence is taken, and a closed root gives none (ValueError); every report path check is fenced by it, a
  failed lookup is a refusal (never no fence), and a write is refused when the path the root was opened from no longer
  names that directory. Enforced at: `theseed.fs.access.PackRoot.identity` (through `theseed.fs.reports.Boundary.of`),
  `theseed.fs.reports.report_target` (`_fence`) and `theseed.fs.reports.write_report` (`Boundary.verify`); captured
  for the probe at `theseed.probe.boundary._run` (`_reports.Boundary.of(pack)`). Held by:
  `kernel/runtime/test_boundary_probe.py`
  `ReportBoundaryTests.test_the_fence_is_the_identity_captured_at_open_not_the_alias_looked_up_again`,
  `test_a_root_alias_retargeted_between_preflight_and_publication_refuses_to_publish`,
  `test_a_boundary_that_disappears_or_is_replaced_refuses_publication`,
  `test_a_boundary_that_cannot_be_looked_up_is_a_refusal_never_no_fence`,
  `test_the_probe_publishes_only_while_the_root_alias_still_names_the_pack` (a table of alias states),
  `test_the_fence_is_the_directory_the_root_holds_whatever_its_path_names_by_then` (this platform's backend, the
  handle's on Windows, and the fallback x a root replaced by another directory or by a link: 4 cases),
  `test_a_closed_root_gives_no_fence` (2 backends).
- **A scratch failure tells the caller only that the scratch directory is unavailable.** When the private scratch
  directory cannot be made, or fails once it was made (a write that finds the disk full or too many files open, the
  directory moved or replaced during the call, a read-back that cannot reopen it, the directory gone), the tool result
  is one stable message with no host path in it, the bounded diagnostic (which candidate was tried, why it was
  refused, what stopped the directory) goes only to the operator's stderr, and the directory is still removed.
  Enforced at: `theseed.mcp.tools.private_scratch` (creation, `SCRATCH_UNAVAILABLE`) and
  `theseed.mcp.tools.SeedTools.run_tool` (every ScratchError of a call). Held by: `scripts/test_seed_mcp.py`
  `TestSigtermDeferral.test_an_unusable_temporary_directory_is_a_tool_error_without_the_host_path`,
  `TestTempDirSelection.test_an_unusable_tmpdir_is_a_tool_error_and_never_falls_back_to_somewhere_else`,
  `test_a_relative_tmpdir_is_refused`, `test_a_tmpdir_that_is_a_file_is_refused`,
  `test_a_world_writable_tmpdir_without_the_sticky_bit_is_refused`,
  `test_a_tmpdir_the_server_cannot_write_to_is_refused`,
  `TestScratchFailureAfterCreation.test_every_failure_after_creation_is_the_one_stable_message` (5 failures after
  creation) and `TestScratchWritesAreAnchored` (the directory, or an ancestor, renamed during the call: 2 cases).
- **The MCP upload tool takes no persona file.** `validate_zone_files` writes and validates a zone's README,
  environment, NPC cards and quests only; a `personas/` path is refused (personas are validated where they lie, by
  `validate_zone` and `audit_pack` on the root), and the documentation says so. Enforced at:
  `theseed.mcp.tools.check_zone_relpath` (`ZONE_FILE_PATTERN`, also the input schema). Held by:
  `scripts/test_seed_mcp.py` `TestTools.test_validate_zone_files_limits_and_allowlist` and
  `TestInputSchemas.test_the_file_schema_carries_the_name_and_size_rules` (tables of refused relpaths, `personas/p.md`
  among them).
- **A name no file can have is refused like any name that is not plain.** A name or a path holding NUL, or a lone
  surrogate the file system encoding cannot encode (on POSIX one that stands for no undecodable byte: a name made of
  undecodable bytes stays a name), is refused before anything is opened, as every other name that is not plain is:
  OSError EINVAL below a root and for a path (a root's, a named file's, a descriptor walk's), UnsafeReportPath for a
  report destination, ScratchError in the scratch directory; never the ValueError os.open raises, which passes every
  `except OSError` and reads as the signal of a closed root. Enforced at: `theseed.fs._posix.unspellable` (through
  `check_spelling`), called by `theseed.fs.access._plain_parts` for every name below a root and at each entry point
  that takes a path: `PackRoot.open`, `SaveRoot.open`, `access._base`, `read_named`, `access._read_regular`,
  `_posix.open_beneath` (and its `_start`), `reports.report_target`, `reports.report_identity`, `scratch.make_dir_at`,
  `write_file_at`, `open_temp_parent`, `_windows.open_path`. Held by: `sdk/python/tests/test_fs.py`
  `UnspellableNameTests.test_every_operation_below_a_root_refuses_it_as_a_name_that_is_not_plain` (28 operations x 6
  names, each compared with its refusal of `..`), `test_the_fallback_refuses_it_the_same_way` (the same on the
  fallback), `test_every_operation_on_a_path_refuses_it_with_its_own_refusal` (20 operations x 6 names on POSIX, 17 on
  Windows, 7 again on the fallback), `test_a_name_that_is_undecodable_bytes_is_still_a_name`.
- **A published name is given only to the file that was written.** `publish` writes a private temporary and gives the
  name to it alone: on POSIX (and the fallback) by a hard link of the temporary's name that never follows a link
  there, after which the name must be the very file the temporary's descriptor wrote; one a writer of the directory
  swapped in meanwhile (a link, a hard link, another file) never keeps the name, which is taken back (OSError ESTALE,
  never FileExistsError: nothing was published), and nothing else gets a name from it; on Windows the rename goes
  through the handle of the file written. Enforced at: `theseed.fs.saves.SaveRoot.publish` (`_LINK_AS_IT_IS` and the
  identity check after the link). Held by: `sdk/python/tests/test_saves.py`
  `PublishSwapTests.test_a_temporary_swapped_before_it_gets_the_name_never_gets_it` (2 backends x 4 swaps: a link to a
  file outside, a link to a file in the save, a hard link to a file outside, another file; and the control that
  publishes).
- **A private read reads only what is this user's alone, the save directory itself included.** `read_private` (what
  the server reads its token with) reads a file only while the save directory, every directory between it and the
  file, and the file are this user's alone (POSIX: owned by this user, no permission for its group or for others;
  Windows: owned by this user or the owner this process gives what it makes, no allow entry for anyone but the user,
  SYSTEM and Administrators); the save directory is looked at first, as the root holds it, so one that others may
  enter or change is refused, naming it, whatever lies below it. Enforced at: `theseed.fs.saves.SaveRoot.read_private`
  (`refuse(0, ...)` on each backend). Held by: `sdk/python/tests/test_saves.py`
  `PrivateReadTests.test_a_save_directory_others_may_use_is_refused_before_anything_below_it` (7 modes x 2 backends,
  and another owner), `PrivateReadTests.test_a_file_or_directory_others_may_use_is_refused` (4 cases x 2 backends)
  and, on Windows, `PrivateReadTests.test_an_access_list_that_lets_others_in_is_refused` (the save directory,
  `secrets` and the token x the grants that let others in, inherit-only ones read through).
- **A moved scratch directory is removed only where it is, as itself.** The scratch directory is removed by its name
  in the parent it was made in while that name still is it, and otherwise where it went (found through `/proc/self/fd`
  or `F_GETPATH`) by its name there, relative to a descriptor of the directory it is in now, once that entry, looked
  at as itself right before the removal, is found to be it; never by a path, so a link swapped in for its new parent
  or another directory put at its new name after it was found and before it was removed loses nothing, and the scratch
  directory is then left, emptied, and reported. Enforced at: `theseed.fs.scratch.Scratch._remove_entry` (through
  `Scratch._remove_from`). Held by: `sdk/python/tests/test_fs.py`
  `MovedScratchRemovalTests.test_a_moved_scratch_directory_is_removed_only_where_it_is` (3 cases: nothing swapped, the
  new parent swapped for a link, another directory at the new name).
- **No open makes a terminal the controlling terminal.** Every open of the SDK that may meet something other than a
  directory (a read below a root, a named file's read, the fallback's read, a save's append, lock and private read)
  says O_NOCTTY, so a terminal device found where a file was expected is refused as no regular file without having
  become the controlling terminal of a process that had none (a server, a daemon). Enforced at:
  `theseed.fs._posix.NOCTTY`, in the last open of `_posix.open_beneath`, `access._read_regular`, `access.read_named`,
  `saves._APPEND`, `saves._LOCK` and the last open of `SaveRoot.read_private` (the scratch directory's opens:
  `scratch._FD_FLAGS` and `_CREATE_FLAGS`). Held by: `sdk/python/tests/test_fs.py`
  `ControllingTerminalTests.test_no_open_makes_a_terminal_the_controlling_terminal` (9 operations, each in a session
  of its own on a pseudo-terminal, a plain open as the control; Linux gives no controlling terminal to a write-only
  open, so `append` holds there either way).
- **A descriptor is given back exactly once, however its read or its write ends.** A descriptor opened for a read or a
  write is closed by the code that opened it, once: never left open when what was opened is refused (a directory where
  a file was expected), and never owned by a file object made from it (`os.fdopen(..., closefd=False)`), so a file
  object failing half-way, as a signal's exception does, neither raises EBADF in place of that exception nor closes a
  number another file has by then. Enforced at: `theseed.fs.access._read_open` (after `_read_regular` checked the
  type, the descriptor in hand) and `theseed.fs.reports.write_report`; already so in `SaveRoot.read_private`,
  `scratch.write_file_at` and the windows writes. Held by: `sdk/python/tests/test_fs.py`
  `DescriptorTests.test_a_refused_read_gives_its_descriptor_back` (6 cases: a directory, by `read_limited` and by
  `read_named`, a device, a FIFO, a file, and the fallback's directory swapped in after its look) and
  `DescriptorTests.test_a_file_object_that_fails_half_way_never_closes_its_descriptor_twice` (3 cases).
- **A tool result never shows where the pack is on this machine.** Every runtime message a tool passes on (a zone that
  is not found, a link on the way, the audit report) has the absolute path of the pack root replaced by `<root>` and
  that of the scratch directory by `<scratch>`, however the message spells it: as it is, or in the visible escapes
  `safe_line` gives a name holding an ideographic space, a no-break space or a zero-width character (every path in a
  runtime message goes through it); the longer spelling goes first, so a place inside the other is named as itself.
  Enforced at: `theseed.mcp.tools.SeedTools.scrub` (used by `load_zone` and `tool_audit_pack`). Held by:
  `scripts/test_seed_mcp.py` `TestHostPathNeverShown.test_in_process` and `test_over_the_transport` (3 calls each on a
  real `--root` whose name holds U+3000, U+00A0 and U+200B: a zone that is not there, a zone and an audit through a
  link) and `test_every_spelling_of_every_place_is_replaced` (4 cases).
- **A termination signal never cuts the scratch directory's creation or removal in half.** SIGTERM, SIGHUP and SIGINT
  (Ctrl+C), and Ctrl+Break on Windows, are turned by the MCP server into one exception no handler swallows, only noted
  while the scratch directory of a call is made or removed and raised once that section is over, so the directory is
  removed and the server exits with 128 + the signal's number; a server started with SIGINT ignored (a background job)
  keeps ignoring it, as Python does. Enforced at: `theseed.mcp.stdio.install_termination_handlers`
  (`TERMINATION_SIGNALS`) and `theseed.mcp.termination` (`_exit_on_signal`, `_hold`, `_release`, around the creation
  and the removal in `theseed.mcp.tools.private_scratch`). Held by: `scripts/test_seed_mcp.py`
  `TestSigtermDeferral.test_every_termination_signal_the_server_installs_is_deferred_the_same_way` (SIGTERM, SIGHUP
  and SIGINT x the creation and the removal: 6 cases, 4 on Windows),
  `test_a_signal_the_server_was_started_ignoring_stays_ignored`,
  `TestSignalsMidCall.test_a_signal_during_validation_exits_with_nothing_left_behind` (SIGTERM, SIGHUP and SIGINT sent
  to a real server held in a call) and, on Windows, `sdk/python/tests/test_fs_windows.py`
  `SignalTests.test_the_mcp_server_turns_ctrl_break_into_its_exit` (Ctrl+Break and Ctrl+C).

## Zone validity (`theseed.core`, `theseed.world`, `theseed.cli`, `theseed.probe`, `theseed.mcp`, the server)

- **A zone is valid when no error was found, whatever was kept.** Every verdict on a zone (the validation result,
  `load_zone`, `World`, its magic system, `seed validate`, `seed play`, `seed preview`, `seed_runtime.py --zone`, the
  probe, the MCP tools, the server's health) asks whether `error_total` is zero, never whether `errors` holds a message:
  a bounded validation keeps at most `max_zone_errors` messages and counts every error, so keeping none cannot turn an
  invalid zone into a playable one. Enforced at: `theseed.core.types.Zone.valid` (the audit, behind `audit_pack` and the
  server's health, counts `error_total` the same way). Held by: `sdk/python/tests/test_world.py`
  `ValidityTests` (an invalid zone validated with `max_zone_errors=0` and a valid control, through the result,
  `load_zone`, `World`, the magic system, five commands and two MCP tools) and `server/seed-server/tests/test_server.py`
  `HealthTests.test_an_error_no_message_was_kept_of_still_fails_health`.

## Server and launchers (`server/`)

- **Header lines are judged as they are read.** A request's header block is validated as physical lines before the
  email-style parser sees it: a line holding a carriage return, a line that is no header (a token name, a colon, one
  line of text; the first line too, which the parser could take for an envelope), a folded line, and a block that ends
  at the end of the file without its empty line are refused with 400 and the connection closed, before anything is
  routed or Expect: 100-continue is answered. Enforced at: `theseed_server.app.HeaderLines.readline`
  (`header_line_problem`; second layer `Handler.header_problem`). Held by: `server/seed-server/tests/test_server.py`
  `HeaderLineTests.test_a_physical_line_that_cannot_be_a_header_is_refused_before_parsing` (a table of 11 cases, each
  with the rule its 400 names),
  `HeaderBlockTests.test_physical_lines_the_parser_would_have_read_differently_are_refused_on_the_wire`.
- **A completed audit is a published answer.** The worker publishes an audit's result as the health answer before its
  job completes, so any `check()` that finds the job done returns that answer with its age and never `(False, None)`;
  the worker slot is released exactly once, in the job's done callback. Enforced at:
  `theseed_server.app.Health._audit` (publication before completion) and `Health._done` (the only release). Held by:
  `server/seed-server/tests/test_server.py`
  `HealthBoundTests.test_a_completed_audit_is_never_a_stale_failure_to_a_concurrent_check`.
- **A mount path is one path, exactly as it resolves.** A mount source holding a control character (U+0000 to U+001F,
  or U+007F), as given or in any component of its resolved path (links followed), is refused by each run script before
  anything is inspected or started, and without being shown: a line feed or a carriage return would not survive as one
  path, and none of them can be shown as it is (an escape could rewrite what the terminal shows). U+007F is refused
  with the others: it is the remaining ASCII control character, no directory name needs it, and NTFS takes it in a
  name (it takes none of U+0001 to U+001F), so on Windows it is the one that can reach a final path. The physical path
  is read with a trailing sentinel so a line feed at its end is never dropped by command substitution and turned into
  a sibling path. On Windows each mount is the final path of the directory that was checked, read from an open handle
  of it (links, junctions, 8.3 names and the trailing dots and spaces Windows drops all resolved), and that path,
  never the one given, is what is checked and what compose gets; a final path that holds a control character, that is
  not on a drive, or that holds a name ending with a dot or a space (which Windows and Docker Desktop read
  differently), is refused. Enforced at: `server/run_linux.sh` and `server/run_mac.sh` (`has_control`, applied in
  `check` and the resolved-path loop; `physical`), `server/run_windows.ps1` (mount source check, `Resolve-Mount`).
  Held by: `server/tests/test_run_scripts.py` `ShellScript.test_a_control_character_in_a_mount_path_starts_nothing` (a
  table of 13 cases: line breaks, a tab, an escape, U+0001, U+001F and U+007F, in a name, above a mount or behind a
  link), `PowerShellScript.test_a_control_character_in_a_mount_path_starts_nothing` (10 cases: 7 characters after the
  path, a directory named with U+007F, and a pack root that is a junction to one, so U+007F is in the final path
  alone; a junction to a name with a tab or an escape skipped, as NTFS refuses those names) and
  `PowerShellScript.test_each_mount_is_the_final_path_of_the_directory_that_was_checked` (8 cases, an 8.3 name where
  the volume makes them; powershell.exe 5.1).
- **Access lists are changed only on the data directory that was inspected.** The data directory's identity (volume
  serial number and file id, of the directory itself: a junction is never followed) is read before anything about it
  is looked at, and must be the one compared with the other mounts. The data directory itself (as given too),
  `secrets` and the token are refused when any of them is a reparse point before any access list is read; a
  foreign-owned or exposed `secrets` directory or token is never repaired, only refused with the command that deletes
  `secrets`; `-ProtectData` repairs the data directory alone, only while that identity is read again right before and
  right after the `icacls` call and its owner is looked at once more right before it: another directory or a junction
  put in its place, or an owner given away, is refused and reported. Enforced at: `server/run_windows.ps1`
  `Get-Identity` (opened with `FILE_FLAG_OPEN_REPARSE_POINT` unless `-Follow`, which only the overlap chains use),
  `$Inspected`, `Assert-NoReparsePoint`, `Assert-Owners`, the exposure refusal, and the `-ProtectData` repair block.
  Held by: `server/tests/test_run_scripts.py`
  `PowerShellScript.test_protect_data_repairs_only_the_directory_that_was_looked_at` (4 cases: a directory put in
  place once compared and once its access list was read, an owner given away, a junction put in place during the
  repair; the first three through a stand-in for the Get-Acl or Resolve-Path cmdlet),
  `.test_a_junction_as_the_data_directory_is_refused_before_anything_is_looked_at`,
  `.test_a_data_directory_replaced_while_it_is_repaired_is_refused_and_reported`,
  `.test_a_secrets_directory_or_token_others_can_use_is_never_repaired`,
  `.test_protect_data_does_not_repair_an_exposed_secrets_directory`,
  `.test_an_owner_other_than_you_system_or_administrators_is_refused` (with powershell.exe 5.1 on Windows).
- **A header block is bounded as it is read.** A request's header block, every line after the request line and its
  empty line too, is read up to 64 KiB (`MAX_HEADER_BYTES`) in all and never a byte past that: the line that would
  take it further is refused with 431 and the connection closed, before anything is routed or Expect: 100-continue is
  answered, however short each line and however few they are. Whatever the server's own limits are set to, the
  container is capped at 512 MiB of memory with no swap beyond it and at 256 processes and threads. Enforced at:
  `theseed_server.app.HeaderLines.readline` (the bytes left of the block; `Handler.parse_request` answers with the
  refusal's status) and `server/compose.yaml` (`mem_limit`, `memswap_limit`, `pids_limit`). Held by:
  `server/seed-server/tests/test_server.py`
  `HeaderLineTests.test_a_header_block_past_its_cap_is_refused_as_it_is_read` (a table of 11 cases, nothing read past
  the cap), `HeaderBlockTests.test_a_header_block_past_its_cap_is_refused_on_the_wire` (5 cases and a control), and
  `server/tests/test_run_scripts.py` `BundleFiles.test_the_container_is_bounded` (6 keys).
- **100 Continue asks only for a body that will be read.** Expect: 100-continue is noted while the headers are parsed
  and answered only when the body is about to be read: after the framing, the origin, the token, the route and its
  method, the content type, Accept and the length all let the request through, and only when there is a body to send;
  a request refused by any of them gets its final answer and no 100, and the body it has not sent is never waited for.
  Enforced at: `theseed_server.app.Handler.read_body` (the only place a body is read; `Handler.handle_expect_100` only
  notes the expectation). Held by: `server/seed-server/tests/test_server.py`
  `ContinueTests.test_a_request_refused_before_its_body_is_read_gets_no_100` (a table of 15 cases),
  `ContinueTests.test_a_request_whose_body_is_wanted_gets_its_100_then_its_answer`,
  `HeaderLineTests.test_expect_100_continue_is_never_answered_while_the_headers_are_parsed`.
- **A failure is answered and logged by its type alone.** A request whose handling raises is answered with `500
  internal error: the request could not be answered` when no answer was begun yet, its connection closed either way,
  and the server goes on serving; the log gets one line naming the route and the exception's type, and what escapes a
  connection's handler otherwise (its setup) one line naming the type: never a traceback or the exception's text,
  either of which may quote the request, and nothing on stderr. A tool or method that raises inside a session is
  answered with the very error the stdio transport gives for it (-32603 and the type), with one log line instead of
  that transport's traceback. Enforced at: `theseed_server.app.Handler.handle_one_request` (`Handler.fail`),
  `Server.handle_error`, and `RpcSession.dispatch`. Held by: `server/seed-server/tests/test_server.py`
  `FailureTests.test_a_failure_while_a_request_is_handled_is_one_line_and_a_clean_end` (a table of 6 cases),
  `FailureTests.test_a_call_that_fails_unexpectedly_is_answered_as_stdio_answers_it_and_logged_in_one_line` (2 cases).
- **The token file is the token, byte for byte, read once from the file itself.** The token file is read as it is and
  never trimmed: a file with anything around the token (a line end, a space) or anything that is no token (32 to 256
  of A-Z, a-z, 0-9, _ and -) stops the start, and the run scripts and `check_server.py` take the file by the same
  rule, printing a fingerprint, or sending the token, only for a file that is the token alone; so the fingerprint a
  script prints is always the one the server's log shows. Each of them reads the token once, 257 bytes at most, and
  judges and hashes (or sends) those very bytes, never a second read. The container writes below the data directory
  and may have put anything at `DATA/secrets` or its token by then, so every reader takes both as themselves: the
  secrets directory must be a directory and the token a regular file, neither of them a link (on Windows, any reparse
  point), and anything else there (a link to a file of the host, a FIFO, a directory) is the reader's failure, with
  nothing of it, or of what a link leads to, read, hashed, shown or sent, and a FIFO found there never opened. The
  shell scripts read in the secrets directory that was looked at (its device and inode checked) through one open file
  whose device and inode are those of the token that was looked at, so a link put in place of either meanwhile is
  never read; a FIFO put in the token's place in the instant between that look and the open can make the read wait,
  never read anything but what the container writes to it. `run_windows.ps1` and `check_server.py` on Windows read
  through one handle of the token itself (opened without following a reparse point at it) that must be a file and no
  reparse point, and whose final path must be the token's own, so nothing is read through a junction or a link at the
  secrets directory; `check_server.py` on POSIX opens the token's directory and then the token without following a
  link at either and without blocking. Enforced at: `theseed_server.token.load_or_create` (`TOKEN_RE` on the whole
  file), `server/run_linux.sh` and `server/run_mac.sh` (`read_token`, `is_token`), `server/run_windows.ps1`
  (`Read-Token` and the fingerprint block), `server/check_server.py` (`read_token`, `TOKEN_RE`). Held by:
  `server/seed-server/tests/test_server.py` `TokenTests.test_a_token_file_is_the_token_alone_byte_for_byte` (a table
  of 16 cases), `CheckServerTests.test_a_token_file_with_anything_around_the_token_is_refused_before_anything_is_sent`
  (13 cases), `CheckServerTests.test_a_token_file_that_is_not_a_file_of_its_own_is_never_read` (5 cases on POSIX, a
  FIFO among them, and 6 on Windows, junctions among them; a missing file), and `server/tests/test_run_scripts.py`
  `ScriptCase.test_a_token_file_is_shown_only_when_it_is_the_token_alone` (16 cases for each script),
  `ScriptCase.test_a_token_that_is_not_a_file_of_its_own_is_never_read` (7 cases for each shell script, FIFOs among
  them; 5 for `run_windows.ps1`, junctions among them),
  `ShellScript.test_a_token_or_secrets_swapped_while_it_is_read_is_never_read` (2 swaps, made by a stand-in stat right
  after the look, for each script), `ShellScript.test_the_fingerprint_is_of_the_bytes_that_were_judged` (the file
  changed right after the read, for each script), with powershell.exe 5.1 on Windows.
- **`check_server.py` sends the token to a loopback address alone.** The token goes over plain HTTP, readable on its
  way, so a `--host` that is not a loopback address as written (`127.0.0.0/8` or `::1`, an IPv4-mapped `127.x.y.z`
  too, one pair of brackets allowed) is refused as a usage error (exit 2) before the token file is read, a name looked
  up or a connection opened, unless `--allow-remote` is given; a name, `localhost` included, is judged by its text
  alone and never looked up, so it never counts as loopback. Enforced at: `server/check_server.py` (`loopback`,
  applied in `main` right after the arguments are parsed). Held by: `server/seed-server/tests/test_server.py`
  `CheckServerTests.test_the_token_goes_to_a_loopback_address_alone_unless_remote_is_allowed` (21 refused hosts, with
  nothing read, looked up or connected; 8 loopback spellings; the default, a loopback address and an allowed name
  served; an allowed remote host asked as told).
- **The health check asks the server itself.** The image's health check asks `/health` on the container's loopback
  directly (`http.client`), never through a proxy named by the container's environment, which docker fills from its
  client's proxy settings: a proxy can neither answer for a server that is down or failing nor hide one that is
  healthy. Enforced at: `server/Dockerfile` (`HEALTHCHECK`). Held by: `server/tests/test_run_scripts.py`
  `BundleFiles.test_the_health_check_asks_the_server_itself_never_a_proxy` (a table of 30 cases: a server down,
  failing or healthy, five proxy variables or none, a proxy that says ok or fail; the check run as the Dockerfile
  writes it).
- **The image is built from pinned inputs only.** The base images are pinned by digest; from PyPI the build takes only
  what a requirements file pins by one version and its SHA-256 hashes, fetched with pip --require-hashes (PyYAML with
  a hash for each platform of the base image, amd64 and arm64); the packages are built without build isolation, so
  nothing else is fetched for them, and installed from those wheels alone; and compose never pulls an image of that
  name (`pull_policy: never`): the run scripts build it from the checkout. Enforced at: `server/Dockerfile` (the build
  stage), `server/requirements-build.txt`, `server/requirements.txt`, `server/compose.yaml` (`pull_policy`). Held by:
  `server/tests/test_run_scripts.py` `BundleFiles.test_everything_the_build_takes_from_outside_is_pinned_by_hash` (the
  bundle's files, and a table of 10 ways of breaking it, each caught),
  `BundleFiles.test_compose_never_pulls_the_image`.
- **The published port is one number from 1 to 65535.** `SEED_PORT` is 1 to 65535 in ASCII digits without a leading
  zero (8765 when it is unset or empty); anything else is refused by each run script before anything is looked at,
  changed or started (compose takes 0 for any free port and 080 for 80, and refuses other values only after the data
  directory was changed), and the stop mode replaces whatever `SEED_PORT` the environment holds with a placeholder.
  Enforced at: `server/run_linux.sh` and `server/run_mac.sh` (the `port` check before the mount checks;
  `SEED_PORT=8765` in `down`), `server/run_windows.ps1` (the `$Port` check; `-Down`). Held by:
  `server/tests/test_run_scripts.py` `ScriptCase.test_a_port_that_is_not_one_from_1_to_65535_starts_nothing` (17
  refused and 4 accepted values, for each script), `ScriptCase.test_down_needs_no_port_either` (3 cases).
- **The container's user and group are each one number from 1 to 2147483647.** The user and the group the container
  runs as (Linux and macOS: `SEED_UID` and `SEED_GID`, or yours; Windows: `-Uid` and `-Gid`, or the image's
  `10001:10001`, never the `SEED_UID` and `SEED_GID` the environment holds) are each 1 to 2147483647 in ASCII digits
  without a leading zero, matched to their very end: 0 is root, and Docker takes no larger one. Anything else is
  refused by each run script right after the port, before anything is looked at, changed or started (Docker would
  refuse a larger one only after `--protect-data` had changed the data directory), and run as root without both set,
  the shell scripts refuse to start. Enforced at: `server/run_linux.sh` and `server/run_mac.sh` (the `uid`/`gid` check
  right after the `port` check), `server/run_windows.ps1` (the `-Uid`/`-Gid` check right after the `$Port` check).
  Held by: `server/tests/test_run_scripts.py`
  `ScriptCase.test_a_user_or_group_that_is_not_one_from_1_to_2147483647_starts_nothing` (17 refused values each for
  the user and the group, with the protect option, a missing mount source never reported and the data directory
  unchanged; 3 accepted values; for each script, powershell.exe 5.1 on Windows),
  `ShellScript.test_the_container_never_runs_as_root` (the root refusal and 6 refused values),
  `PowerShellScript.test_inherited_uid_and_gid_are_dropped_and_root_is_refused` (inherited values dropped, whatever
  they hold; 6 refused values).
- **What the shell run scripts read from `ls` and `stat` fails closed.** The data directory is taken for yours alone
  only when `ls -ld` shows it a private directory mode (each letter of its group and others `-`, but for `S` and `T`,
  which let no one in); anything else counts as open to others: an `ls` that fails or shows nothing, a mode it could
  not read (`d?????????`), anything that is not a directory's mode, and with `--protect-data` the mode must show
  private after `chmod 700`. The identities `stat` gives (device and inode) are compared by the script itself, never
  through `grep` or `head`, and one that cannot be read stops the start; on macOS the entries `ls -le` shows are read
  by the script itself as well, and an `ls -le` that fails or shows nothing at all counts as a list that lets others
  in. Enforced at: `server/run_linux.sh` and `server/run_mac.sh` (`mode`, `open_to_others`, `chain`, `within`, the
  first line of each chain), `server/run_mac.sh` (`has_acl`). Held by: `server/tests/test_run_scripts.py`
  `ShellScript.test_a_mode_that_is_not_seen_to_be_private_counts_as_open` (14 answers of a stand-in `ls -ld`, 9
  refused and 5 private, each with and without `--protect-data`, for each script),
  `ShellScript.test_an_overlap_is_seen_whatever_grep_and_head_answer` (3 overlaps, for each script, with a `grep` and
  a `head` that fail), `RunScript_run_mac_sh.test_an_access_control_list_that_cannot_be_judged_counts_as_one` (3
  cases).
- **`--protect-data` changes the directory that was looked at, by itself.** On Linux and macOS the repair of the data
  directory runs in a subshell whose working directory is that directory, once its device and inode are found to be
  those compared with the other mounts, on `.` and never by its name again, and the start goes on only while the name
  still leads to it (the name is what is mounted): a link or another directory put in its place before or during the
  change is neither changed nor started, and is reported. Enforced at: `server/run_linux.sh` and `server/run_mac.sh`
  (the `made=$( ... )` subshell and the identity check after it). Held by: `server/tests/test_run_scripts.py`
  `ShellScript.test_protect_data_changes_the_directory_that_was_looked_at_or_nothing` (3 cases for each script, the
  swap made by stand-ins for `chmod` and `ls`).
- **Before the start, the secrets directory and its token are judged as themselves.** `DATA/secrets` must be a
  directory and `DATA/secrets/token` a regular file, neither of them a link: anything else there (a link to anywhere,
  one that leads nowhere, a FIFO, a device, a directory, a file in the directory's place) is refused by the Linux and
  macOS run scripts with the command that deletes the secrets directory, `--protect-data` included, before any access
  control list is looked at and before anything is changed or started, so what a link leads to is never judged, opened
  or repaired, and a FIFO is never opened. Enforced at: `server/run_linux.sh` and `server/run_mac.sh` (the `odd` check
  right before the access-list loop; Windows refuses a reparse point there in `Assert-NoReparsePoint`). Held by:
  `server/tests/test_run_scripts.py`
  `ShellScript.test_a_secrets_directory_or_token_that_is_not_itself_is_refused_before_anything_is_looked_at` (7
  placements, each with and without `--protect-data`, for each script; for `run_mac.sh` what a link leads to has an
  allow entry that is never reported).
- **On macOS an access control list is judged as the mode is.** `run_mac.sh` refuses a data directory whose access
  control list has an allow entry (`ls -le`; deny entries alone let no one in), with `chmod -N` and `chmod 700` as the
  fix that `--protect-data` runs the same careful way, and a secrets directory or token with such a list is never
  repaired, only refused with the command that deletes the secrets directory. The list judged is always that of the
  directory or file itself: a secrets directory or token that is a link is refused before any list is looked at, so
  what a link leads to is never judged. On Linux an access control list can give others no more than the mode's group
  letters show, so the mode says it all. Enforced at: `server/run_mac.sh` (`has_acl` and its two uses, after the `odd`
  check). Held by: `server/tests/test_run_scripts.py`
  `RunScript_run_mac_sh.test_an_access_control_list_on_the_data_directory_is_refused_or_removed` (a list of deny
  entries started as it is; an allow entry refused, then removed by `--protect-data`),
  `.test_a_secrets_directory_or_token_with_an_access_control_list_is_never_repaired` (4 cases),
  `.test_a_secrets_directory_or_token_that_is_not_itself_is_refused_before_anything_is_looked_at` (14 cases, what a
  link leads to with an allow entry); real lists on macOS, stand-ins for `ls -e` and `chmod -N` elsewhere.
- **The run scripts use the bundle beside them.** The Linux and macOS run scripts find `compose.yaml`, `compose.env`
  and the Dockerfile in the directory the script itself is in, with `CDPATH` unset before the first `cd`: a `CDPATH`
  in the environment would send the relative `cd` elsewhere (to a decoy bundle of the same name) and make it print
  where it went. Enforced at: `server/run_linux.sh` and `server/run_mac.sh` (`unset CDPATH` before `HERE` is
  computed). Held by: `server/tests/test_run_scripts.py`
  `ShellScript.test_the_bundle_is_the_one_beside_the_script_whatever_cdpath_says` (3 values of `CDPATH`, the script
  run by a relative path, for each script).
- **A start refused for privacy says what to make private.** The server reads its token only while the data directory
  itself, `secrets` and the token are the server's alone, and a refusal says which: a data directory that is not
  private (a token made yet or not) is to be made the server's alone, and the token below it is used again once it is;
  a `secrets` directory or token that is not private, or one the server cannot open, is never trusted again: remove
  `secrets`. Enforced at: `theseed.fs.saves.SaveRoot.read_private` (`NotPrivate.where`, "" for the save directory
  itself) and `theseed_server.token.load_or_create`. Held by: `server/seed-server/tests/test_server.py`
  `TokenTests.test_a_start_refused_for_privacy_says_what_to_make_private` (3 refusals, on every platform) and
  `TokenTests.test_a_data_directory_others_may_change_stops_the_start_until_it_is_private` (4 modes, with and without a
  token, POSIX).

## NPC memory and saves (`theseed.memory`, `theseed.session`, `seed play`)

- **A vendor's memory lives under its own zone or nowhere.** A tier whose memory its zone owns (VENDOR) is kept only
  under `memory/zones/<zone_id>/<npc_id>/` for the valid zone id its policy names for it: without one (a zone that
  states no id, a policy given the tier alone) every store operation on that NPC raises `MemoryRuleError` and nothing
  is read or written, never the companion namespace `memory/<npc_id>/`; a policy never gives such an NPC the zone of a
  second zone it was learned from (a zone without an id counts as a zone of its own, a given tier does not lift the
  check, a given zone stays); and the session goes on without that NPC's memory for the turn, with a note naming it,
  the others recalled and recorded as usual. Enforced at: `theseed.memory.stores._StoreLogic._place` (and
  `theseed.memory.policy.TierPolicy.add_zone`; per NPC in `theseed.session.engine.Session._recall` and
  `Session._remember`). Held by: `sdk/python/tests/test_memory.py`
  `ZoneScopedStorageTests.test_without_a_zone_id_a_vendor_keeps_and_reads_nothing` (a table of 6 policies x 2 stores x
  8 operations, plus the index rebuild),
  `ZoneScopedStorageTests.test_a_policy_never_gives_a_vendor_the_zone_of_another` (a table of 10 cases),
  `ZoneScopedStorageTests.test_a_vendor_with_a_zone_id_keeps_its_memory_there_and_a_reset_clears_it` (2 stores);
  `sdk/python/tests/test_session_memory.py`
  `ZoneWithoutAnIdTests.test_a_vendor_of_a_zone_without_an_id_is_noted_and_the_others_remember` (2 stores).
- **One number, one event id; the index only holds what it committed.** An event id is exactly the spelling
  `event_id()` writes (`e-`, ASCII digits, a number from 1 to 999,999,999, zero-padded to six below a million and
  never padded above), wherever an id is read: an event's id, its evidence, what it supersedes, a ledger line and a
  citation of the core impressions; every other spelling of a number (a leading zero, `e-000000`, digits of another
  script) is refused, so the ledger (deduplicated by id) and the SQLite index (keyed by number) never disagree. A
  store's index takes the events of a ledger update only after the SQL transaction that adds their rows commits; an
  update that fails leaves the index as it was, the store discards an index whose update failed, and a first build
  that fails leaves no index and no open connection. Enforced at: `theseed.memory.events.EVENT_ID_RE` / `EVENT_ID`
  (used by `MemoryEvent` and `theseed.memory.consolidation.SOURCE_RE`) and `theseed.memory.stores.SqliteStore._grow`
  (with `_current` and `_build`). Held by: `sdk/python/tests/test_memory.py`
  `EventIdTests.test_only_the_spelling_event_id_writes_is_an_id` (a table of 6 canonical and 19 other spellings x id,
  supersedes, evidence, core citation), `EventIdTests.test_a_ledger_line_that_spells_a_number_another_way_is_no_event`
  (19 cases), `IndexUpdateTests.test_an_update_that_fails_part_way_leaves_the_index_as_it_was` (4 cases),
  `IndexUpdateTests.test_a_store_discards_an_index_whose_update_failed_and_builds_it_again` (2 cases),
  `IndexUpdateTests.test_a_first_build_that_fails_leaves_no_index_and_no_connection`.
- **An event id is never given twice for one NPC.** Before any change that removes events (a forget, a consolidation,
  a zone reset, memory newer than a save discarded), the NPC's counter is made one past every id of the validated
  ledger as it is before the change, and written, under the NPC's lock (after the new files are measured, before the
  first is written): a save of an earlier version without `next_id` never gets back an id it removed, in this store or
  in one opened later. A counter that is there but cannot be read (a link, a directory, a read error) stops the change
  and every id given instead of being taken as absent; one that holds no number lets the ledger decide; the counter
  can say that every id was given (1,000,000,000), and forgetting gives none back. Enforced at:
  `theseed.memory.stores.SqliteStore._replace` through `_hold_ids` and `_counter` (allocation:
  `SqliteStore._append_event`; the in-process store: `InMemoryStore._replace` / `_append_event`). Held by:
  `sdk/python/tests/test_memory.py` `IdCounterTests.test_no_change_that_removes_events_frees_an_id` (a table of 6
  changes x a save with and without the counter x 2 stores, reopened),
  `IdCounterTests.test_a_counter_that_cannot_be_read_stops_every_change` (4 read failures x record, forget,
  consolidate), `IdCounterTests.test_a_counter_without_a_number_lets_the_ledger_decide` (9 contents, and the exhausted
  counter).
- **Every inference the ledger keeps cites events the ledger keeps.** After a consolidation (and a forget), every
  inferred event of the ledger cites only events of the ledger, and every line of the core impressions rests only on
  them: what cited a duplicate that was merged cites the event that stays for it; an inference whose evidence went
  with no equivalent (an echo, a superseded event, one the tier's cap trimmed, one forgotten or discarded, an id the
  ledger never held) goes too, through any chain of inferences, before the core is made; what rests on what goes is
  found in time linear in the ledger. Enforced at: `theseed.memory.consolidation.settle` (with `dependents`), called
  by `plan_consolidation` after the merge and after the trim (forget: `_StoreLogic._forget` through `dependents`).
  Held by: `sdk/python/tests/test_memory.py`
  `EvidenceTests.test_after_a_consolidation_every_inference_cites_the_ledger` (a table of 8 ledgers x 2 stores, each
  consolidated then forgotten from), `EvidenceTests.test_the_report_and_the_log_count_the_inferences_that_went`,
  `EvidenceTests.test_what_rests_on_what_goes_is_found_in_linear_time` (a chain of 20,000 inferences).
- **Cutting the consolidation log costs time linear in its size.** consolidation.md is kept within `MAX_LOG_BYTES` by
  keeping the newest whole entries that fit (always the newest one) after the line that says older ones were cut; each
  entry is measured once and the log is put together once, however many short entries it holds, and the store in
  memory keeps its log by the same rule. Enforced at: `theseed.memory.stores.trim_log` (used by `SqliteStore._replace`
  and `InMemoryStore._replace`). Held by: `sdk/python/tests/test_memory.py`
  `LogTrimTests.test_the_newest_entries_that_fit_are_kept` (a table of 6 logs x 4 limits, against the slow
  definition), `LogTrimTests.test_a_log_of_many_short_entries_is_cut_in_linear_time` (2 MiB of short entries),
  `LogTrimTests.test_a_change_cuts_the_log_it_writes_and_the_store_in_memory_does_too` (2 stores).
- **No memory directory is made past what a store lists.** No directory below `memory/` is ever made to hold more
  entries than a store lists of it (`MAX_MEMORY_ENTRIES`): every missing directory of an NPC's place (`zones`, a zone,
  the NPC) is made under the makers' lock `memory/.lock`, after the directory it goes in has been listed again and
  found to have room for it (the lock file counted, and room for the lock itself checked before it is made); a record
  that would need one more directory where there is none is refused (`MemoryRuleError`) with nothing made, and two
  makers at once never pass the limit, so a store opened later, at the exact threshold, reads every NPC an earlier one
  made. Enforced at: `theseed.memory.stores.SqliteStore._walk` (under `SqliteStore._dir`). Held by:
  `sdk/python/tests/test_memory.py` `DirectoryRoomTests.test_a_directory_is_filled_up_to_the_limit_and_never_past_it`
  (3 cases: memory/, a zone's directory, memory/zones/; each reopened at the threshold),
  `DirectoryRoomTests.test_a_full_directory_made_by_hand_takes_nothing_more`,
  `DirectoryRoomTests.test_two_makers_at_once_never_pass_the_limit`.
- **The world save is the commit point of memory.** No NPC remembers a turn later than the world save its session is
  set to: when a save is resumed (`Session.resume`, `SaveGame.resume`), when a save without `world.json` is begun
  (`SaveGame.start`, turn 0) and when a world save fails (`SaveGame.write`, back to the save on disk), every NPC
  directory of the store, whatever its policy knows of it, loses the events of a later turn and every inference
  resting on one, under the NPC's lock: its counter stays past every id it gave (no id twice), its core is rebuilt
  from what is kept by the rules version of consolidation (any other core only loses the lines resting on what went),
  its next consolidation looks at its whole ledger again, and consolidation.md keeps a backup first (unreadable ledger
  lines included, as for a forget); an NPC with nothing newer is not touched; an NPC that cannot be brought back is
  refused until it can be (every operation trying again first, back to the earliest save asked for); a read-only store
  (`seed preview --memory`) shows exactly what the return would leave and writes nothing. Enforced at:
  `theseed.memory.stores._StoreLogic.discard_after` / `_discard_place` (the plan:
  `theseed.memory.consolidation.plan_rewind`; the refusal: `_StoreLogic._place`; the read-only view:
  `SqliteStore._view`), called by `theseed.session.engine.Session.rewind_memory` from `Session.resume`,
  `theseed.session.save.SaveGame.start` and the failure path of `SaveGame.write`; the command line:
  `theseed.cli.runtime.run`, `preview_save`, `save_now`. Held by: `sdk/python/tests/test_memory.py`
  `DiscardAfterTests` (10 tests over both stores: later events and what rests on them, a save without a counter,
  nothing newer changes nothing (3 turns), the core rebuilt, the next consolidation, a zone directory that cannot be
  listed, a vendor's and an unknown NPC's place, unreadable lines backed up by a return and a forget, the read-only
  view equal to the written result, 3 failures x 2 stores refused until caught up);
  `sdk/python/tests/test_session_memory.py` `CommitPointTests` (resume, a failed world save then resume, a crash
  before the world save, a save without world.json; 2 stores each); `sdk/python/tests/test_save.py`
  `CommitPointCommandTests` (an older save resumed with `seed preview` and `seed play`, a save without world.json, a
  world save failing during play).
- **The core impressions never rest on an event the ledger lost.** A change that takes events out of an NPC's ledger
  (a forget, a consolidation, a zone reset, a return to a save) writes the new core before the new ledger, and the new
  core rests only on events the new ledger keeps: a change that stops part way (a write refused, the process ended)
  leaves a core resting only on events the ledger on disk holds. A return to a save, even one with nothing newer, and
  a forget of anything take a core that cites an id its ledger does not hold (left by an earlier version, a hand edit,
  a save from elsewhere) as work to do: those lines go (a tier that rebuilds its core rebuilds it by the rules), the
  hand-written lines stay, and trying the change again finishes it, in the store that failed or in one opened later.
  Enforced at: `theseed.memory.stores.SqliteStore._replace` (the order; `InMemoryStore._replace` keeps it too) and,
  for the lines left behind, `theseed.memory.consolidation.plan_rewind` and
  `theseed.memory.stores._StoreLogic._forget`. Held by: `sdk/python/tests/test_memory.py`
  `PartialChangeTests.test_a_change_that_stops_after_some_of_its_files_leaves_no_core_line_resting_on_what_went` (3
  changes x 4 files whose write fails x 2 retries, against the change that never failed) and
  `PartialChangeTests.test_a_core_that_cites_an_id_its_ledger_lacks_is_work_for_a_return_and_a_forget` (2 policies x 4
  operations x 2 stores).
- **A place of memory that a return could not list is brought back before it is used.** A return to a save
  (`discard_after`) that cannot list every place of the memory (a directory of it that is a file or a link, a listing
  that fails for any reason, a directory holding more entries than a store lists) brings back what it listed and marks
  the whole store behind: every other place is brought back to that save before it is next used (or refused while it
  cannot be), once, to the earliest save it was not brought back for, until a return lists every place again; the
  return raises MemoryRuleError, so the session says that not all of the memory was brought back. Enforced at:
  `theseed.memory.stores._StoreLogic._place` through `_pending` (the marker: `_unlisted` and `_reached`, set by
  `_StoreLogic.discard_after`) and `theseed.memory.stores.SqliteStore._places` (no listing failure escapes it). Held
  by: `sdk/python/tests/test_memory.py`
  `UnlistedPlacesTests.test_a_place_that_was_not_listed_never_remembers_past_the_save` (5 failures: memory/zones a
  file, a link, and memory/, memory/zones and a zone's directory failing to list once) and
  `UnlistedPlacesTests.test_each_place_is_brought_back_to_the_earliest_save_it_was_not_brought_back_for`;
  `sdk/python/tests/test_session_memory.py`
  `CommitPointTests.test_a_directory_of_memory_that_cannot_be_listed_never_lets_a_companion_remember_past_the_save`.
- **A return to a save costs time linear in what it lists, and what it lists is bounded in all.** A return lists each
  directory of the memory once (memory/, memory/zones/ and every zone's directory), and the listing that found a place
  is the one its directory is checked by, as the walk to it would check it (a directory, no sibling whose name differs
  from it only in case, nor from one above it): the place is known from then on, never found again by listing every
  directory above it; and a place that listing finds unusable (such a sibling there or above it, which every operation
  refuses) is put behind at once, as one that could not be brought back, and never walked to, so a save whose every
  directory has a case twin costs no more. It lists at most MAX_RETURN_ENTRIES entries in all (each directory at most
  MAX_MEMORY_ENTRIES); past that it is incomplete, and what it did not list is brought back when it is used (the rule
  above). Enforced at: `theseed.memory.stores.SqliteStore._places` (through `_listing`; it says which places are
  usable) and `theseed.memory.stores._StoreLogic.discard_after` (an unusable place is put behind without
  `_discard_place`). Held by: `sdk/python/tests/test_memory.py`
  `ReturnCostTests.test_a_return_lists_each_directory_of_the_memory_once` (3 saves, every entry it lists counted),
  `ReturnCostTests.test_a_return_walks_to_no_place_a_case_twin_makes_unusable` (3 saves whose every companion, zone
  and vendor directory has a case twin, every entry it lists counted, and the twins refused when used),
  `ReturnCostTests.test_a_return_lists_no_more_than_its_budget_and_brings_back_the_rest_when_used` and
  `ReturnCostTests.test_a_return_never_takes_a_directory_another_differs_from_only_in_case` (3 NPCs x 2 operations).
- **Every minute and turn of the memory is a number no ranking overflows on.** An event's world minute and turn, a
  recall's clock and a consolidation's clock are whole numbers from 0 to MAX_NUMBER (2**53, every whole number up to
  it exactly a float), wherever they are made or read: an event made past it, a recall or a consolidation asked at a
  clock past it is refused (MemoryRuleError), and a ledger line past it is no event (backed up and moved out by the
  next change), so a line of minute 10**400 never makes a return to a save or a consolidation overflow and an NPC is
  never refused for good for it. Enforced at: `theseed.memory.events.MemoryEvent` and `RecallQuery` (`MAX_NUMBER`,
  through `_int`) and `theseed.memory.events.check_minute` (called by
  `theseed.memory.stores._StoreLogic.consolidate`). Held by: `sdk/python/tests/test_memory.py`
  `NumberBoundTests.test_a_minute_or_a_turn_past_the_bound_is_refused_where_it_is_made_or_read` (10 values x an
  event's minute and turn, made and read from a ledger line, a recall's and a consolidation's clock on 2 stores) and
  `NumberBoundTests.test_a_ledger_line_past_the_bound_never_stops_a_return_or_a_consolidation` (a minute and a turn of
  10**400 in a ledger trimmed by its tier's cap).
- **Words never remove what the engine confirmed or the author wrote.** An event is removed by `supersedes` only when
  a later event of equal or higher trust names it: trust is `witnessed` and `authored` (what the engine confirmed,
  what the pack's author wrote), then `inferred` (a conclusion of consolidation), then `told` and `narrated` (words
  someone said, prose a model wrote); an earlier event, the event itself and an echo supersede nothing. Enforced at:
  `theseed.memory.consolidation.superseded_ids` (`TRUST`, used by `plan_consolidation`). Held by:
  `sdk/python/tests/test_memory.py` `SupersedesTests.test_only_a_later_event_of_equal_or_higher_trust_supersedes` (5 x
  5 origins x later, earlier and itself: 75 cases) and
  `SupersedesTests.test_a_store_keeps_what_words_tried_to_supersede` (2 stores).
- **A core the rules make always fits what it is read back with.** A rebuilt core keeps the first hand-written lines
  that fit MAX_HAND_BYTES (64 KiB, each with its line feed; the old core is backed up in consolidation.md first), and
  a core that only loses lines (a tier that does not rebuild it) comes back as it was when none of its lines rests on
  what went, never a byte larger: no return to a save, consolidation or forget is refused for the size of the core it
  would write, and no NPC is refused for good because a person wrote much into its core. Enforced at:
  `theseed.memory.consolidation.build_core` (`_first_that_fit`) and `theseed.memory.consolidation.without_events`.
  Held by: `sdk/python/tests/test_memory.py`
  `HandLinesRoomTests.test_a_core_of_hand_lines_near_its_size_is_rebuilt_and_keeps_the_first_that_fit` (4 sizes up to
  the one a core is read with x a return and a consolidation, and 20,000 hand lines) and
  `HandLinesRoomTests.test_a_core_only_cleared_of_lines_never_grows`.
- **A core is never believed as read.** What a store hands out as an NPC's core impressions is laid out as the rules
  lay out a core: the title, the hand-written lines under their heading, then each section the rules write. Under the
  engine-confirmed heading it shows only the line the rules write for a witnessed event of the NPC's ledger (one id,
  the event's own text); a line the engine did not write there is not shown at all; under the other sections of the
  rules only lines whose cited ids the ledger holds; and every hand-written line, wherever else it stood (a note a
  person appended under the last section included), under the hand-written heading, where a rebuild keeps it too, as
  one line (every line break in it a space) that no reader takes for a heading (the # marks it starts with go, a line
  of only = and - goes). A heading behind any character a reader skips (`visible_form`: a format character, the
  combining grapheme joiner, a variation selector, a filler) is read as the heading it looks like, so what a forged
  one holds is checked as such. No line but a heading names a section the rules write (the facts, the impressions of
  people, the author's settings, the inferences), in any spelling a reader reads as that name (compatibility forms
  folded, combining and enclosing marks, spaces and what a reader skips left out: behind a skipped character, after a
  quote mark, at the end of a line of ids, as a bold label), and no line outside the engine-confirmed section says
  what the engine says of what it confirmed (`引擎確認`); such a line is dropped, and an event whose line would be one
  gets no line of a rebuilt core (it stays a memory to recall). The title and the hand-written heading are left out of
  that rule on purpose: what a forged one would head is trusted no more than any hand-written line, and 手寫 is an
  everyday word. A core the rules wrote comes back as it is. A rebuilt core keeps hand-written lines the same way, so
  a forged heading never survives a consolidation either. Enforced at: `theseed.memory.consolidation.shown_core`
  (called by `InMemoryStore.core` and `SqliteStore.core`), `theseed.memory.consolidation._claims` (through `_letters`;
  used by `shown_core`, `_hand` and `build_core`), `_hand` and `_heading` (used by `hand_lines`, `shown_core` and
  `confirmed_problem`). Held by: `sdk/python/tests/test_memory.py`
  `CoreAsReadTests.test_a_core_is_shown_only_as_far_as_its_ledger_holds_it` (33 forged cores x 2 stores, and a core
  the rules wrote), `CoreAsReadTests.test_a_hand_line_that_reads_as_a_heading_never_survives_a_rebuild_as_one` (33 x 2
  stores), each read the way any reader may split it, with what a reader skips left out,
  `CoreAsReadTests.test_a_line_the_rules_did_not_write_is_never_shown_under_one_of_their_sections` (4 sections x 5
  spellings x 2 stores), `CoreAsReadTests.test_a_note_appended_to_a_core_the_rules_wrote_is_shown_and_kept_as_a_note`
  (2 stores) and `CoreAsReadTests.test_an_event_whose_text_names_a_section_gets_no_line_of_the_core` (2 stores);
  `sdk/python/tests/test_session_memory.py`
  `WhatTheModelsSeeTests.test_a_core_forged_in_a_save_never_brings_an_unconfirmed_fact_into_a_request`.
- **A day is consolidated only after the world save of what ended it.** When the world's main cycle completes a loop
  in a turn or a wait, every NPC that keeps memory is consolidated at the start of the next `act()` or `advance()`,
  never in the turn or wait that ended the day. A session with a save (`SaveGame`) does this only at the first
  `act()` or `advance()` after a world save that succeeded covers the day's end (the last saved world minute falls
  in that day or a later one): the world save after a line (`seed play`) comes first, so a consolidation never folds a
  committed event into one of a turn whose world save may still fail, a failed world save leaves every event the
  earlier saves committed as they were, and the day stays owed until a save covers it. A session without a save (a
  standalone `Session`, including one resumed directly from an in-memory snapshot) consolidates at the first `act()`
  or `advance()` after the day's end, as it always did. Enforced at:
  `theseed.session.engine.Session._end_of_day`, called only at the start of `Session.act` and `Session.advance`;
  `Session._covers` (a session without a save covers every day, a session with one only a day its last successful
  save's minute covers); `Session.save_opened` and `Session.saved`, called by
  `theseed.session.save.SaveGame.start`, `SaveGame.write` and `SaveGame.resume`. Held by:
  `sdk/python/tests/test_session_memory.py`
  `CommitPointTests.test_a_day_that_ends_in_a_turn_is_consolidated_only_after_the_world_save_of_that_turn` (2 stores:
  a turn and a wait), `CommitPointTests.test_a_session_resumed_without_a_save_consolidates_a_day_when_it_ends`,
  `EndOfDayTests`; `sdk/python/tests/test_save.py`
  `FailedDayEndSaveCommandTests.test_a_failed_day_ending_save_leaves_the_memory_as_the_save_left_it` and
  `FailedDayEndSaveCommandTests.test_with_successful_saves_the_day_is_still_consolidated_as_one_play`; the golden
  scenarios `memory_vendor` and `memory_companion` (the consolidation in the step after the wait that ended the day,
  every request the same).
- **A day a save owes is consolidated when the save is resumed.** A save keeps the last day whose end its session had
  handled (`consolidated_day` in `world.json`), and a session resumed from it starts from that day: a day the last
  turn or wait before the save ended is consolidated at the start of the next `act()` or `advance()` of the resumed
  session, so a game stopped after any line and resumed leaves the memory exactly as playing on would. A save that
  holds no such day (written before it was kept), or one past the day its world is in (a pack whose days grew longer),
  counts the world's day as handled; a day that is not a whole number from 0 is no save (SaveError). Enforced at:
  `theseed.session.save.SaveGame._write` (it writes `Session.consolidated_day`), `SaveGame.read` (the check) and
  `SaveGame.resume`, through `theseed.session.engine.Session.resume` (`consolidated_day`). Held by:
  `sdk/python/tests/test_session_memory.py`
  `OwedDayTests.test_a_day_that_ended_before_the_save_is_consolidated_when_the_save_is_resumed` (2 stores x a day
  ended by a turn and by a wait, each against the session that went on: ledger, core and log),
  `OwedDayTests.test_a_save_that_holds_no_day_counts_the_day_its_world_is_in_as_handled` (4 saves);
  `sdk/python/tests/test_save.py`
  `OwedDayCommandTests.test_a_day_ended_by_the_last_line_before_a_stop_is_consolidated_when_play_goes_on` (`seed
  play` stopped after a day-ending turn and after a day-ending `/wait`, then run again: the save byte for byte as one
  uninterrupted play) and `SaveGameTests.test_a_save_that_is_not_one_is_refused` (6 days that are no whole number
  from 0 among its cases).
- **A refused play changes no save.** `seed play` (and `seed_runtime.py`) checks its text model and reads `--script`
  before a save is opened, made or resumed: a command refused for either (no configured text model; a script that is
  missing, not UTF-8 or larger than MAX_SCRIPT_BYTES) exits 2 having made no save directory, written nothing into one
  and brought no memory back to a save, with --memory or --save alike. Enforced at:
  `theseed.cli.runtime.ready_to_play`, called by `theseed.cli.runtime.run` before `SaveRoot.open`. Held by:
  `sdk/python/tests/test_save.py` `RefusedPlayTests.test_a_refused_play_makes_writes_and_rewinds_nothing` (4 refusals
  x --memory and --save x an existing save whose memory runs ahead of it and a new directory).

## Installation and CI (`sdk/python/check_install.sh`, the installers, `.github/workflows/validate.yml`)

- **The install check writes and removes only a directory of its own.** `check_install.sh` makes one new directory
  (`mktemp -d`) inside the work directory it is given (which must exist; by default the temporary directory), copies
  the sources into it (the packages, with templates/ and the kernel spec), prunes from the copy the build/, dist/ and
  *.egg-info a build may have left next to them, and makes every install and build from that copy; every path it
  keeps is absolute and taken as given (a CDPATH of the environment is not used), so changing to the checkout to run
  the commands never makes one of them name another place; on every exit (a pass, a failure at any step, SIGHUP,
  SIGINT, SIGTERM) it removes that directory and nothing else, so the checkout's build/ and *.egg-info and whatever
  the work directory held survive. Enforced at: `sdk/python/check_install.sh` (`WORK=$(mktemp -d …)`, the copy,
  `cleanup` and its traps). Held by: `sdk/python/tests/test_install.py`
  `InstallCheckTests.test_files_that_were_there_survive_and_nothing_the_check_made_is_left` (14 cases: a stand-in
  interpreter failing at each step or passing, with a given, default, missing or relative work directory, relative
  paths with a CDPATH holding the same names, or a work directory given as a link to one that holds a link outside)
  and
  `InstallCheckTests.test_an_interrupted_check_removes_its_own_directory_and_nothing_else` (3 signals x 2 work
  directories).
- **The install check follows no symbolic link out of its own directory.** Copied as it is, a link among the sources
  would be a link in the copy, and what the check prunes from the copy or a build writes into it would land wherever
  the link points. So a link anywhere in what `check_install.sh` copies (a package, its `src/`, anything below them,
  `templates/`, `kernel/KERNEL_SPEC.md`) is refused (exit 2, every link named) before the interpreter is run or
  anything is made; the build artifacts are pruned from the copy only, by a walk below it that follows no link (a link
  with an artifact's name is removed as itself); and the copy is looked at again before anything is built from it, so
  a source swapped for a link after the first look is refused too. Whatever such a link points at, outside the
  checkout and the work directory, stays as it was. Enforced at: `sdk/python/check_install.sh` `refuse_links` (on the
  sources, then on the copy) and `prune_artifacts`. Held by: `sdk/python/tests/test_install.py`
  `InstallCheckTests.test_a_symbolic_link_in_what_the_check_copies_is_refused_before_anything_is_copied` (11 links,
  each to a sentinel directory outside: a package, the meta package, a `src/`, a directory below it, a `build/`, an
  `*.egg-info`, a package's file, a link to nothing, `templates/`, a template, the kernel spec) and
  `InstallCheckTests.test_a_link_that_appears_in_the_copy_is_not_followed_and_nothing_is_built_from_it` (5 links a
  stand-in cp plants in the copy: a package, a `src/` and `templates/` refused, a `build/` and an `*.egg-info` pruned
  as themselves).
- **The wheel install takes the SDK from the wheels the check built, and shows it.** In its regular environment
  `check_install.sh` gives pip every SDK wheel it built (one per package, each in a directory of its own) as a file,
  never an SDK name: pip could resolve a name from the package index (or from a directory of wheels to look in) to a
  distribution the check did not build, so only the third-party dependencies (PyYAML) are left to be resolved by name,
  from the index or, with `SEED_WHEELHOUSE`, from there; a package pip made no single wheel for stops the check before
  anything is installed from the wheels. Then, in each environment, `sdk/python/tests/installed_from.py` holds what
  pip recorded as each SDK distribution's origin (its `direct_url.json`) to what the check made: the very wheel file
  (its URL, its hash when one is recorded, the version in its name) in the regular environment, the very package
  directory of the copy, installed editable, in the other; an SDK distribution with no recorded origin (taken by
  name), with one anywhere else, or one the check did not make fails it. Enforced at: `sdk/python/check_install.sh`
  `install_built_wheels` and `installed_from`, and `sdk/python/tests/installed_from.py` `problem`. Held by:
  `sdk/python/tests/test_install.py`
  `InstallCheckTests.test_the_regular_install_is_given_each_sdk_wheel_built_as_a_file_and_shown_to_come_from_it` (4
  cases: from the index, offline from a wheelhouse, relative paths, a package pip made no wheel for) and
  `InstalledFromTests.test_an_sdk_distribution_passes_only_when_pip_recorded_what_the_check_made_as_its_origin` (15
  environments: from the wheels, with and without a recorded hash, or editable from the copy, and one distribution
  taken by name, from a file of the same name elsewhere, with another hash, from an index URL, editable instead, of
  another version, missing, from the checkout, not editable, from its wheel instead; an SDK distribution not made; a
  third-party one by name).
- **CI runs the SDK as it is installed, not only from its sources.** On every system of the `tests` matrix the
  packages are installed with that system's installer (`dev-install.sh`; on Windows `dev-install.ps1` under Windows
  PowerShell) into a fresh virtual environment, and the installed `seed --help`, `seed validate`, `seed audit
  --strict`, `seed-mcp --help` and an MCP session with `--checkout` (`sdk/python/tests/seed_mcp_session.py`, which
  passes only when the templates of the checkout named are listed) run from outside the checkout; on Linux the install
  check runs too. The installers (and the install check) take every package after the ones its pyproject.toml depends
  on, and an installer exits with pip's status. Enforced at: the `tests` job of `.github/workflows/validate.yml` (its
  two installed-SDK steps and the install-check step). Held by: `sdk/python/tests/test_install.py`
  `WorkflowTests.test_every_system_installs_the_sdk_fresh_and_runs_it_from_outside_the_checkout` (3 systems),
  `WorkflowTests.test_the_install_check_runs_on_linux`,
  `McpSessionTests.test_it_passes_only_when_the_checkout_given_is_served` (5 cases),
  `InstallerTests.test_every_installer_lists_every_package_after_the_ones_it_depends_on` (3 lists),
  `InstallerTests.test_dev_install_sh_hands_pip_its_arguments_and_exits_with_pips_status` and
  `InstallerTests.test_dev_install_ps1_hands_pip_its_arguments_and_exits_with_pips_status` (4 pip outcomes and a
  missing interpreter each; the second with powershell.exe on Windows, its output redirected as in CI).

## World state (`theseed.world`)

- **The temperature is a finite number: its phase's range held to its ends, then rounded to a tenth.** Whatever
  finite ends a pack gives a phase's `temp_c_range` and whatever the minute, the temperature is the range interpolated
  over the phase, held between its two ends, and only then rounded to the nearest tenth: when the difference of the
  ends overflows a float (ends of opposite signs near the largest float) each end is weighted on its own, and a result
  that float arithmetic carries past an end (in a phase so long that the share of it a minute stands for rounds to 1)
  is brought back to that end before the rounding; so the state a request carries is strict JSON, never NaN or
  Infinity. The rounding coming last, the temperature lies within the range when its ends are tenths, and up to 0.05
  degrees outside an end that is not (`[0.01, 0.02]` reports 0.0). Enforced at:
  `theseed.world.state.World.temperature`. Held by: `sdk/python/tests/test_world.py`
  `TemperatureTests.test_the_temperature_and_the_state_stay_finite_for_every_finite_range` (12 ranges x 10 minutes,
  the planner request's state block parsed as strict JSON),
  `TemperatureTests.test_a_phase_too_long_for_its_share_to_be_exact_stays_within_its_range` (3 ranges),
  `TemperatureTests.test_the_temperature_is_held_to_its_range_and_then_rounded_to_a_tenth` (4 ranges whose ends are no
  tenths x 10 minutes) and `TemperatureTests.test_an_ordinary_range_is_interpolated_as_before`.

## The knowledge-boundary probe (`theseed.probe`)

- **A quote is a piece of one string the narrator wrote.** A judge's evidence holds a PASS or a FAIL only when one of
  the NPC's lines, the narration, or one choice holds it exactly as written, never when it runs across the line breaks
  the probe joins the lines (and the choices) with for the judge and the report; a deterministic precheck looks at
  each of those strings on its own, so it never finds a phrase across a join either; and the excerpt a report shows of
  a quote or a hit outside the lines is cut from the one string it was found in, around the very place it was matched
  (a judge's quote: where `quote_source` matched it as written, never an earlier passage that only reads the same once
  whitespace is evened out). The judge prompt states the rule. Enforced at: `theseed.probe.boundary.quote_source`
  (asked by `apply_evidence_rule` and `quoted_part`; it gives the offset of its match, which `quoted_part` cuts the
  excerpt around) and `theseed.probe.boundary.precheck_detail` (each string through `turn_strings`). Held by:
  `kernel/runtime/test_boundary_probe.py`
  `QuoteSourceTests.test_a_quote_stands_only_within_one_string_the_narrator_wrote` (10 cases through `probe_npc`),
  `QuoteSourceTests.test_the_rule_takes_each_string_on_its_own` (8 cases),
  `QuoteSourceTests.test_a_precheck_finds_a_phrase_only_within_one_string` (4 cases and 2 direct calls) and
  `QuoteSourceTests.test_the_excerpt_shows_the_passage_the_quote_was_matched_in` (4 cases: a tab, an ideographic
  space, within one choice, and the same passage twice).

## Golden turns (`tests/golden/`)

- **A golden fixture does not depend on the caller's model environment.** The harness runs every command it records
  (`seed preview`, the probe's dry run) without any SEED_ variable and gives the caller's back afterwards: an
  endpoint, a model or a key a shell set up for playing cannot change what a fixture holds, nor can an endpoint the
  command refuses stop it before it prints anything. Enforced at: `tests/golden/adapter.py` `_seed`
  (`_without_seed_environment`). Held by: `sdk/python/tests/test_golden.py`
  `CallerEnvironmentTests.test_a_command_scenario_records_its_fixture_whatever_the_callers_model_environment` (7
  environments x the preview scenario and the probe's dry run, the environment unchanged after each).

## Validation diagnostics (`theseed.pack`)

- **A zone's diagnostics are the same, in the same order, in every process.** Every NPC identity (id, name, aliases)
  is walked once, in the order its card declares it, so which identities collide is said in that order whatever the
  hash seed of the process, and a cap on the cross-file diagnostics keeps the same ones every time. Enforced at:
  `theseed.pack.analysis._cross_validate` (the identity walk). Held by: `sdk/python/tests/test_pack.py`
  `IdentityOrderTests.test_identity_diagnostics_come_in_the_order_declared_whatever_the_hash_seed` (six shared
  identities; 8 hash seeds x no limits and a cap of 3).
