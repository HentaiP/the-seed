# Invariants

Each rule below is stated once, enforced at one place in the code (its choke point), and held by a test that checks
it over a table of cases rather than one example. A change that breaks a rule fails that test; a new code path that
could break one must go through its choke point.

## Model credentials and destinations (`seed play`)

- **A key or a header goes only to the host it was bound to.** With a models file, the key variable and the headers
  the file gives a capability go only to the host (scheme, host, port) the file itself gives that capability (its own
  endpoint or base_url, else the top-level base_url), and only when its requests end up there. Any other host (from
  an option, from SEED_LLM_BASE_URL, or of a capability the file gives none) takes no header of the file and only the
  key `--api-key-env` names, which binds only such hosts, or the one key the file gives that very host; otherwise
  `seed play` stops. Without a models file there is nothing of a file to bind. Enforced at:
  `theseed.cli.runtime._bind_keys`. Held by: `sdk/python/tests/test_cli_models.py`
  `KeyRuleTests.test_the_rule_for_every_capability_host_and_key` (160 cases: five capabilities, four ways the file
  gives a host, four places the final host comes from, with and without `--api-key-env`) and
  `KeyRuleCaseTests.test_the_cases` (12 cases).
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
