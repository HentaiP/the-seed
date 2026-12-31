# Models: five capabilities, one HTTP client

Source: `theseed.llm` (`contracts.py`, `client.py`, `adapters.py`, `decision.py`, `fakes.py`, `models.py`). The engine
never branches on a model's name: a model name is an opaque string sent to the endpoint (and, for embeddings, an index
version key compared for equality). Endpoints are described by their shape only: "an OpenAI-compatible endpoint", "a
typed-questions decision endpoint".

## The five capabilities

| Capability | Call | Network adapters | Not configured | Scripted fake |
| :--- | :--- | :--- | :--- | :--- |
| `TextGeneration` | `chat_json(messages, schema, name, temperature=None) -> dict` | `OpenAICompatible` | `UnconfiguredText` raises `NotConfigured` | `FakeText(script)` |
| `Decision` | `evaluate(state, questions) -> dict` | `TextBackedDecision`, `DecisionHTTP`, `TypedQuestionsHTTP` | `UnconfiguredDecision` answers `{"status": "not_configured", "answers": {}}`, never raises | `FakeDecision(script=None)` |
| `Embedding` | `embed(texts) -> list[list[float]]` | `OpenAIEmbedding` | `UnconfiguredEmbedding` raises `NotConfigured` | `FakeEmbedding(dimensions=64, model_id="fake-embedding")` |
| `Speech` / `CloneSpeech` | `synthesize(voice_ref, text, lang=None) -> (bytes, meta)` | `OpenAISpeech` (no cloning adapter ships) | `UnconfiguredSpeech` raises `NotConfigured` | `FakeSpeech(script=None)` |
| `Transcription` | `transcribe(audio, lang=None) -> str` | `OpenAITranscription` | `UnconfiguredTranscription` raises `NotConfigured` | `FakeTranscription(script="")` |

Every adapter answers `capabilities()` (`configured`, `languages`, `streaming`, `flags`; an embedding's also
`dimensions` and `model_id`). `ModelSet(text=..., decision=..., embedding=..., speech=..., transcription=...)` holds all
five; whatever is not given is the Unconfigured stand-in.

What uses them today:

| Capability | Used by |
| :--- | :--- |
| text | the planner and the writer of `seed play`, the probe's writer and judge |
| decision, embedding | the optional second lane of NPC memory recall only |
| speech, transcription | nothing yet: `seed play` accepts and checks their options, and play stays text only |

## The text model: an OpenAI-compatible endpoint

`OpenAICompatible(base_url, model, api_key=None, temperature=0.8, max_tokens=1200, extra=None, timeout=600, *,
user_agent=None, headers=None, session_id=None)` posts to `<base_url>/chat/completions`. A real request of
`seed play` carried exactly the keys `max_tokens`, `messages`, `model`, `response_format`, `temperature`, with:

- `response_format`: `{"type": "json_schema", "json_schema": {"name": <schema name>, "strict": true, "schema": ...}}`
  (names: `turn_plan`, `turn`, `boundary_probe`, `boundary_verdict`, `decision`);
- `temperature`: 0.3 for the planner, `--temperature` (default 0.8) for the writer, 0.2 for the probe's writer and 0.0
  for its judge and for decisions answered by the text model;
- `max_tokens`: 1200 unless `--extra-body` sets another value.

The whole response is read by one strict decoder, and so is the reply inside it: a key repeated anywhere (the
response repeating `content`, `message` or `choices` as much as the reply repeating a field) refuses the turn as it is,
without a retry, and an integer of more than 64 digits is a value no field takes. The answer's
`choices[0].message.content` is then parsed: a leading `<think>…</think>` block and a ` ```json ` fence are removed,
then it must be one JSON object (more than 16 levels and invalid Unicode are handled failures). The engine checks the
object against the same schema itself, because an endpoint need not enforce it.

**The endpoint must accept `response_format` of type `json_schema`.** There is no fallback to another response format
in this version: an endpoint that refuses the request answers with an error status, and the turn reports a service
error (for example `（模型服務錯誤：HTTPError, HTTP 400）`).

Options of `seed play`, `seed preview` and `seed probe`:

```bash
export SEED_LLM_BASE_URL=http://127.0.0.1:8000/v1    # the default of --base-url (after a models file's)
export SEED_LLM_MODEL=your-model                     # the default of --model (after a models file's)
export SEED_LLM_API_KEY=...                          # the key, read from the environment only
seed play pack/zones/zone-001 --pack-root pack --base-url http://127.0.0.1:8000/v1 --model your-model --temperature 0.8 --extra-body '{"top_p":0.9}'
seed probe pack/zones/zone-001 --pack-root pack --base-url http://127.0.0.1:8000/v1 --model your-model --judge-model your-judge-model
```

`--extra-body` is a JSON object added to every request: it may not set `model`, `messages`, `temperature`,
`response_format`, `stream`, `n`, `tools` or `tool_choice`, and may not hold NaN, Infinity or numbers like `1e999`. A
model that writes out its reasoning can be given the endpoint's own switch to turn that off here.

## Keys

- The key comes from the environment variable `SEED_LLM_API_KEY`, never from an option. It is sent as
  `Authorization: Bearer <key>` and never printed, logged or written to a report.
- A capability can name another variable with `api_key_env` in the models file, and `--api-key-env SEED_<NAME>` names
  it on the command line; it must be named `SEED_<NAME>` (capital letters, digits, `_`), so neither can make the SDK
  read another program's secret.
- A key goes only where it was meant to. With a models file, each of the five capabilities, whether its section is in
  the file or not, has the host (scheme, host and port) the file alone gives it: its own `endpoint` or `base_url`,
  else the top-level `base_url` it inherits. Its key variable (the one the file names, else the default
  `SEED_LLM_API_KEY`) and the file's headers of that capability go to that host, and only when its requests end up
  there (an option may name another path on the same host).
- Every other host takes no header of the file and the key variable `--api-key-env` names: a host an option gives
  (`--base-url`, which is also the default host of the others, `--<capability>-base-url`, `--<capability>-endpoint`),
  the host `SEED_LLM_BASE_URL` gives, and any host of a capability the file gives none. Without `--api-key-env` such a
  host takes the one key the file itself gives that very host (its top level's or another section's), and when the
  file gives it none, or two different ones, `seed play` stops (`--embedding-base-url sends the embedding requests to a
  host the models file does not give them; name the variable that holds the key for that host with --api-key-env
  SEED_<NAME>, or give that host in the models file`; `SEED_LLM_BASE_URL sends the text requests to ...` when the
  environment gave it). `--api-key-env` never names the key of a capability whose URL the file gives, and naming it
  where it binds nothing is refused too.
- Without a models file there is no key or header of a file to keep: every capability takes `--api-key-env`, else
  `SEED_LLM_API_KEY`.
- Where the file sends requests is checked before any option is put with it: a `base_url` or `endpoint` that is not
  an http(s) URL with a host (`null` included: leave the key out to take the default) is refused whatever the options
  say, without being quoted.
- A key never appears in a configuration file: `api_key` there is refused.
- A local endpoint without authentication needs no key: leave the variable unset.

## The network rules

Every adapter talks through one client, `theseed.llm.client.Endpoint`:

- Requests go to the configured endpoint only, built from its parsed parts: `http`/`https`, a host; a URL with
  `user:password@` or a `#fragment` is refused before any request (`base URL may not carry user:password@ credentials
  or a #fragment (the value is not echoed)`; another scheme: `base URL must be http(s)://host/... (the value is not
  echoed: it may carry credentials)`).
- A route is appended to the path and a query stays a query: `/v1` gives `/v1/chat/completions`, and `/v1?api-version=1`
  gives `/v1/chat/completions?api-version=1`.
- Redirects are refused (the turn note reads `（模型服務錯誤：HTTPError, HTTP 302）`); use the final URL.
- Proxy settings from the environment are ignored.
- A response is read up to 8 MiB (audio: 32 MiB); JSON is checked for depth and Unicode before anything walks it.
- A failure is reported by its category and HTTP status only (`HTTPError, HTTP 401`, `URLError (ConnectionRefusedError)`,
  `TimeoutError`, `BadStatusLine`, `IncompleteRead`): never its message, URL or body, which could carry a credential.
  What the client raises carries nothing more either: an `HTTPError` with its status and no URL, a `TransportFailure`
  (a `URLError`) with its category, or a decoding failure that quotes nothing of the response (no key it repeated; a
  `JSONDecodeError` whose `doc` is empty), no other error chained to it. A report shows an endpoint as scheme, host,
  port and path only.
- A key or a URL that a request could not carry is refused when the endpoint is configured, without being quoted: a key
  with a space, a line break or a non-ASCII character (`the key holds a space, a line break or a character a request
  header cannot carry (it is not shown): the variable must hold the key alone`), a URL with a space or a control
  character, or a path or query that is not ASCII (percent-encode it).

## User-Agent

Every request says `User-Agent: the-seed/0.2.0` (the SDK version), never the HTTP library's default, which some
services refuse. `--user-agent TEXT` (or `user_agent` in the models file, at the top or per section) replaces it:
1-256 printable ASCII characters, no space at either end. `--user-agent` replaces every `user_agent` of the file.
A bad value: `--user-agent: a User-Agent is 1-256 printable ASCII characters, without control characters or spaces at
either end (the value is not echoed)`.

## Extra headers and `{session}`

Some compatible endpoints require extra headers, for example a per-conversation session id:

```bash
seed play pack/zones/zone-001 --pack-root pack --base-url http://127.0.0.1:8000/v1 --model your-model --header 'X-Example-Session={session}'
```

- `--header NAME=VALUE` adds a header to the **text** model's requests (repeatable). In the models file every
  capability section can have its own `headers` object; `--header` replaces the text section's header of the same name
  (any case).
- `{session}` in a value becomes a random id (uuid4) made once per `Session` (per run for `seed probe`): every request
  of that session says the same id; it comes from randomness alone.
- At most 16 headers; a name is an HTTP token, given once; a value is printable ASCII, not empty, no space at either
  end; name and value as sent at most 1 KiB.
- Refused names (any case): `Authorization`, `Proxy-Authorization`, `Host`, `Content-Length`, `Content-Type`,
  `Transfer-Encoding`, `Connection`, `Cookie`, `User-Agent` (use `--user-agent`), `Keep-Alive`, `Proxy-Connection`,
  `TE`, `Trailer`, `Upgrade`, `Expect`.
- Values are never shown: errors name the header by position (`--header: header 1: may not set Authorization (the
  client sets it, or it carries credentials or frames the request)`, `--header: header 1: give NAME=VALUE (the option
  is not echoed)`).

## The models file: `seed play --models FILE`

One JSON object (at most 64 KiB, no repeated keys, no NaN). This file, run against a local stand-in endpoint, gave a
text model with a session header, decisions answered by the text model, and embeddings from a whole URL:

```json
{
 "base_url": "http://127.0.0.1:8000/v1",
 "user_agent": "my-game/1.0",
 "text": {"model": "your-model", "temperature": 0.8, "max_tokens": 1200,
          "headers": {"X-Example-Session": "{session}"}},
 "decision": {"via": "text"},
 "embedding": {"model": "your-embedding-model", "endpoint": "http://127.0.0.1:8000/v1/embeddings", "dimensions": 8}
}
```

```bash
seed play pack/zones/zone-001 --pack-root pack --script actions4.txt --models models.json --memory saves/one
```

The stand-in saw, in order: the planner (`/v1/chat/completions`, `User-Agent: my-game/1.0`, `X-Example-Session` set),
two `/v1/embeddings` calls (with `dimensions: 8`, no session header), one `decision` call through the text model (with
the text model's headers), then the writer. `ModelSet.from_config(...).configured()` for this file is
`{'text': True, 'decision': True, 'embedding': True, 'speech': False, 'transcription': False}`.

| Where | Keys |
| :--- | :--- |
| top level | `base_url`, `api_key_env`, `timeout`, `user_agent` (defaults for every section), and the sections `text`, `decision`, `embedding`, `speech`, `transcription` |
| every section | `model`, `base_url`, `api_key_env`, `timeout` (1-3600 s, one deadline for the whole request: connecting to every address of the host in turn, the TLS handshake, sending and every byte of the answer; default 600 for text, 120 otherwise), `user_agent`, `headers` |
| `text` | also `temperature` (0-2, default 0.8; `null`: none is sent), `max_tokens` (default 1200), `extra_body`, `extra_body_by_call`, `schema_limits` (default `true`) |
| `decision` | also `via` (`text` or `http`), `temperature` (with `via: text`, default 0.0), `endpoint` |
| `embedding` | also `dimensions` (1-16384), `endpoint` |
| `speech` | also `voice` |

`extra_body` goes with every request of the text model. `extra_body_by_call` gives one kind of request fields of its own,
over those of `extra_body` with the same name: `turn_plan` (a turn's plan), `turn` (its narration), `decision` (a decision
answered `via: text`) and `support_reply` (a server's support). Any other name is refused. For a model that thinks before
it answers, this is where the planner may think and the writer not; how that is said is the service's own, for example:

```text
"text": {"model": "your-model", "extra_body_by_call": {"turn_plan": {"reasoning_effort": "low"},
                                                       "turn": {"thinking": {"type": "disabled"}}}}
```

`--extra-body`, when given, replaces both. A file without `extra_body_by_call` sends the same bytes as before there was one;
an older version refuses a file that has it.

Two keys are for services that refuse part of what is sent otherwise. `"temperature": null` sends none, not even the one the
planner asks for. `"schema_limits": false` says `minItems`, `maxItems` and the other limits of a reply in its descriptions
and not as keywords; the engine holds a reply to them either way. An older version refuses a file with either.

A section without `model` (and a `decision` without `via: text`) leaves that capability unconfigured. Every value is
taken from an option given on the command line, else from the file, else from the environment's defaults
(`SEED_LLM_BASE_URL`, `SEED_LLM_MODEL`): `--base-url` and `--model` set the text section (`--temperature` and
`--extra-body` too, when given); `--<capability>-model` and `--<capability>-base-url` set those sections;
`--decision-endpoint`, `--embedding-endpoint`, `--decision-via-text` and `--embedding-dimensions` replace what they
name. An option that says where a capability's requests go replaces all the file says about it: a
`--<capability>-base-url` replaces the file's whole `endpoint` and `via: text`, an endpoint option the file's
`base_url` and `via: text`, `--decision-model` the file's `via: text` (a model of its own is a decision service), and
`--decision-via-text` the whole decision section; options that contradict each other are refused together. Which key
goes with each host is decided after that (see Keys). Real refusals:

| Message | Fix |
| :--- | :--- |
| `unknown keys ['voice']; the configuration takes ['api_key_env', 'base_url', 'decision', 'embedding', 'speech', 'text', 'timeout', 'transcription', 'user_agent']` | `voice` belongs in the `speech` section |
| `text: keys are never written in a configuration: name the variable in api_key_env` | remove `api_key`; set `api_key_env` |
| `text: a key variable must be named SEED_<NAME> (capital letters, digits and _)` | rename the variable |
| `text: base_url is needed (in the section or at the top of the configuration)` | add `base_url` |
| `embedding: give the endpoint (the whole URL) or a base_url, not both` | keep one |
| `decision: via text needs a configured text model` | configure `text` |
| `decision: a typed-questions endpoint needs a model` | add `--decision-model` (or `model`) |
| `--decision-via-text and --decision-endpoint do not go together` (or `--decision-model`, `--decision-base-url`) | choose one |
| `--embedding-endpoint and --embedding-base-url do not go together` | choose one |
| `--base-url sends the text requests to a host the models file does not give them; name the variable that holds the key for that host with --api-key-env SEED_<NAME>, or give that host in the models file` | add `--api-key-env SEED_<NAME>`, or the host to the file |
| `SEED_LLM_BASE_URL sends the text requests to a host the models file does not give them; name the variable that holds the key for that host with --api-key-env SEED_<NAME>, or give that host in the models file` | add `--api-key-env SEED_<NAME>`, or `base_url` to the file |
| `--api-key-env names the key for a host an option or SEED_LLM_BASE_URL gives, and no capability is sent to one: a host the models file gives takes the key the file names for it (api_key_env)` | name the key with `api_key_env` in the file, and drop `--api-key-env` |
| `--models: text: base_url must be text (leave it out to take the default)` | remove `"base_url": null`, or give a URL |

(`seed play` prints them after `seed play: error: ` and exits 2.)

## Decisions: typed questions over listed candidates

The engine lists the candidates; a model picks among them; an answer off the list makes the whole result `error`.

```python
questions = {"m1": {"type": "yes_no", "instructions": "這段記憶和此刻相關嗎？", "criteria": {}},
             "who": {"type": "choice", "instructions": "誰先開口？", "criteria": {"a": "燈守", "b": "擺渡人"}},
             "fog": {"type": "score", "instructions": "霧有多濃？",
                     "criteria": [["thin", "薄霧"], ["thick", "濃霧"], ["blind", "伸手不見五指"]]}}
```

- `choice`: one key of `criteria` (key -> what it means). `yes_no`: a boolean; no candidates. `score`: one key of its
  levels, ordered lowest first (`[key, text]` pairs, or an object in insertion order), with a probability.
- 1-64 candidates per question, at most 64 questions; `state` and questions together at most 24 KB, refused before
  any call.
- The result: `{"status": "selected" | "not_configured" | "error", "answers": {name: {"choice", "yes",
  "probability"}}}` (and `error` with a reason when it failed). A missing or extra answer, a wrong type or a probability
  outside [0, 1] makes the whole result `error`; nothing of it is used.

The adapters:

| Adapter | Wire | CLI |
| :--- | :--- | :--- |
| `TextBackedDecision(text, temperature=0.0)` | the text model under schema `decision`, every candidate an enum | `--decision-via-text`, or `"decision": {"via": "text"}` |
| `TypedQuestionsHTTP(url, model)` | `POST` to exactly `url` | `--decision-endpoint URL --decision-model NAME`, or `"decision": {"model": ..., "endpoint": ...}` |
| `DecisionHTTP(base_url, model=None)` | `POST <base_url>/decide` with `{"model"?, "state", "questions"}`, answered by a result object (the SDK ships no such service) | `--decision-model NAME [--decision-base-url URL]`, or `"decision": {"model": ...}` |
| `FakeDecision(script=None)` | none: the first candidate (yes for `yes_no`, probability 1 for `score`) unless scripted | tests |

The typed-questions request for the questions above (from the adapter's own builders): the state becomes compact JSON
text with sorted keys, `yes_no` is asked as `noul`, a score sends its level texts in order:

```json
{"model": "your-decision-model", "state": "{\"scene\":1,\"此刻\":\"燈夜\"}", "questions": {"m1": {"type": "noul", "instructions": "這段記憶和此刻相關嗎？"}, "who": {"type": "choice", "instructions": "誰先開口？", "criteria": {"a": "燈守", "b": "擺渡人"}}, "fog": {"type": "score", "instructions": "霧有多濃？", "criteria": ["薄霧", "濃霧", "伸手不見五指"]}}}
```

It expects `{"answers": {name: ...}}` with each answer of the type asked: `{"type": "noul", "noul": p}` (yes when
p >= 0.5); `{"type": "choice", "choice", "confidence", "probabilities"}` (a listed key, probabilities over listed keys
only, the chosen one included); `{"type": "score", "score", "confidence", "legend", "probabilities"}` (the legend must
name the levels sent, in order, as `{"0": text, ...}`; the answer is the most probable level, the lower one on a tie).
Anything else is `error`, and extra answers are ignored. Real results (the stand-in at `/typed` answered `noul` 0.9):

```python
questions = {"who": {"type": "choice", "instructions": "誰先開口？", "criteria": {"a": "燈守", "b": "擺渡人"}},
             "fog": {"type": "score", "instructions": "霧有多濃？",
                     "criteria": [["thin", "薄霧"], ["thick", "濃霧"], ["blind", "伸手不見五指"]]}}
print(FakeDecision().evaluate({"scene": "燈夜"}, questions))
print(FakeDecision({"who": "c"}).evaluate({"scene": "燈夜"}, questions))
text = FakeText([{"name": "decision", "reply": {"who": {"choice": "b"}, "fog": {"choice": "thick", "probability": 0.7}}}])
print(TextBackedDecision(text).evaluate({"scene": "燈夜"}, questions))
typed = TypedQuestionsHTTP("http://127.0.0.1:8000/typed", "your-decision-model")
print(typed.evaluate({"此刻": "燈夜"}, {"m1": {"type": "yes_no", "instructions": "這段記憶和此刻相關嗎？", "criteria": {}}}))
```

```text
{'status': 'selected', 'answers': {'who': {'choice': 'a', 'yes': None, 'probability': None}, 'fog': {'choice': 'thin', 'yes': None, 'probability': 1.0}}}
{'status': 'error', 'answers': {}, 'error': 'who: the answer is not one of the listed candidates'}
{'status': 'selected', 'answers': {'who': {'choice': 'b', 'yes': None, 'probability': None}, 'fog': {'choice': 'thick', 'yes': None, 'probability': 0.7}}}
{'status': 'selected', 'answers': {'m1': {'choice': None, 'yes': True, 'probability': 0.9}}}
```

## Embeddings: base URL or whole URL

`OpenAIEmbedding(base_url, model, *, api_key=None, dimensions=None, timeout=60, user_agent=None, headers=None,
session_id=None, route="embeddings")` posts `{"model", "input": [texts]}` (and `dimensions` when given) and expects
`{"data": [{"index", "embedding"}, ...]}`: one vector per text, all of one size.

**`route` decides the URL.** By default `"embeddings"` is appended to `base_url`. With `route=None`, `base_url` is the
whole endpoint URL and nothing is appended: that is what `--embedding-endpoint URL` and `"endpoint"` in the models
file do, for services that host embeddings under another base than chat. A direct API user who passes a whole URL and
keeps the default route asks for `.../embeddings/embeddings`; against a local stand-in that serves `/v1/embeddings`:

```python
whole = "http://127.0.0.1:8000/v1/embeddings"
OpenAIEmbedding(whole, "your-embedding-model").embed(["燈籠"])                 # HTTPError, HTTP 404
OpenAIEmbedding(whole, "your-embedding-model", route=None).embed(["燈籠"])     # an 8-number vector
OpenAIEmbedding("http://127.0.0.1:8000/v1", "your-embedding-model").embed(["燈籠"])   # an 8-number vector
```

`capabilities()` states `model_id` (the model name) and `dimensions`: the key an index of vectors is versioned by.
Another model or size rebuilds the vectors; two models' vectors are never mixed. At most 256 texts of 32,768 characters
per request. CLI: `--embedding-model NAME` with `--embedding-base-url URL` (default `--base-url`) or
`--embedding-endpoint URL`, and `--embedding-dimensions N`.

## Speech and transcription

| Adapter | Request | Answer |
| :--- | :--- | :--- |
| `OpenAISpeech(base_url, model, *, voice=None, ...)` | `POST <base>/audio/speech`, JSON `{"model", "voice", "input", "response_format": "wav"}` | WAV bytes (checked: `RIFF`…`WAVE`); meta `{"format": "wav", "bytes", "voice"}` |
| `OpenAITranscription(base_url, model, ...)` | `POST <base>/audio/transcriptions`, multipart: `file` (`audio.wav`, `audio/wav`), `model`, `response_format=json`, `language` when given | `{"text": ...}` |

A voice is a name of 1-64 letters, digits or `_.:-`; a text to speak is at most 4,096 characters; an upload at most
25 MiB; a language a tag such as `zh-Hant` or `en`. `CloneSpeech` (a voice cloned from reference audio, `voice_ref` being
the audio's bytes or a path) is an interface only: no adapter ships. `seed play` accepts `--speech-model`,
`--speech-base-url`, `--transcription-model` and `--transcription-base-url` (and the models file's `speech` and
`transcription` sections), checks them and puts them in the `ModelSet`, but nothing calls them yet; a program can
reach them as `ModelSet.speech` and `ModelSet.transcription`.

## Fakes for tests and offline runs

`FakeText(script)` answers from a script, one entry per call, in order: JSONL text (one object per line) or a list of
the same objects. Two entries from a real run (`sdk-api.md` shows it):

```text
{"name": "turn_plan", "reply": {"player_intent": "點燈", "beat": "玩家點亮淺灘的燈籠", "progress": "推進劇情", "on_stage": [], "set_flags": ["mw_shallows_relit"]}}
{"name": "turn", "reply": {"narration": "火光沿著河岸亮起來。", "present": [], "dialogue": [], "choices": ["找擺渡人", "回燈守塔"]}}
```

An entry has a `reply` (a JSON value, or a string that is the raw reply text, so malformed replies can be scripted)
or an `error` (`refused`, `timeout` or `http500`, raised as the call's transport failure), and optionally the `name`
the call must ask with. Lines starting with `#` are comments. A script that runs out, or a call with another schema
name, raises `ScriptError` (the run stops: the script no longer fits the engine). `calls` keeps every request and
`remaining()` counts the entries left. `FakeEmbedding` hashes words and character pairs into deterministic vectors;
`FakeSpeech` returns scripted audio or a silent WAV; `FakeTranscription` returns scripted text.
