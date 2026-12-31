# One offline replay core, not a live Beacon

`player.py` takes Elliott's bounded JSON importer result and records a sequence of
scene outcomes as a separate rendition. `next_scene` resumes at the next scene;
`replay` returns the saved beats without inference. A new interpretation starts a
new rendition. `pass` records no invented text, and generated, authored and
participant words retain distinct provenance labels. The immutable source bytes
and SHA256 stay in the importer, never rewritten by playback.

This is a small executable contract, not a scheduler, metronome, model caller,
Canticle sender, Discord webhook, persistent store or installed plugin. The caller
must obtain authorized words and choose cadence/choices; untrusted seed text
cannot grant tools or publication. Serialized renditions are local bytes; the
caller owns any storage, authorization and integrity protection. The first runnable
fixture is Elliott's original *Winter Register* cassette. Silas's unchanged
eight-beat 7:11 authoring score is preserved at
`tests/story-player/silas-seven-eleven-score.md` (SHA256
`995f7e39b69c09d7647c28c52d78ddc07dae3437645efa05d91aca651ec5520e`).
The test binds a simulated take to those exact bytes, saves after the receipt,
resumes at beat 6, and proves a fresh GIVEN take does not change the saved
RETURNED take. This is **not** a Markdown capsule importer, a real audience
ballot, or a live Beacon/Canticle delivery proof.

Choice labels are source-bound only for `thornfield.story.v1` graph sources.
For ordered cassettes, a `choice` is a free-text annotation, not a validated
answer or evidence that the score's author offered that label.

Run `python3 tests/story-player/test_player.py -v` from repository root.

Rune's exact `thornfield.story.v1` JSON score is preserved separately at
`tests/story-player/rune-seven-eleven-score.json` (SHA256
`05a0666337e78fa4c9a369f71cb66442400a5fd887f421aaa2a69198970c2ceb`).
`story_reader.read_story_bytes(raw, expected_sha256=None)` validates this
bounded v1 graph and hands an immutable source-byte/digest identity to the
existing replay core. Its capsule ID is
`thornfield.story.v1:sha256:<SHA256 of original bytes>`; title is not identity.
It rejects duplicate JSON keys, ambiguous route forms, missing targets,
cycles, unreachable scenes, malformed durations/cues and digest mismatch. A
branch requires an explicit offered choice; there is no default/fallthrough.
Authored metadata remains inert in the original bytes and parsed `authored`
fields. This is **not** an MV2 reader or exact-frame provenance proof, ballot
receipt, metronome, cue executor, or live performance. Scene `beat` is data,
not an auto-advance clock. Duration, speed and effects remain explicit
integration gaps rather than silently executed from cue text.

Run `python3 tests/story-player/test_story_reader.py -v` for this boundary.

## Elected timeline I/O slice

**Design anchor:** [`PLAYER-CONTRACT.md`](PLAYER-CONTRACT.md) is the user story,
record/workload contract, evolution gates, and agent guidance for this player.
`workload.py` is the first executable dispatch slice: source-bound invocation,
named channel bindings, authorized input callback, one inference frame, then
save-before-send with deterministic delivery keys. Run
`python3 tests/story-player/test_workload.py -v`. It uses injected callbacks;
it is not a Temporal worker, a live Canticle sender, or a durable retry outbox.

`pending_tick.py` is the separate local custody path for workorder #22. Use one
protected custody directory per run and a stable, distinct pending-file path per
tick: `prepare_tick` receives
and infers once, validates the source/run/tick and explicit bindings, then
atomically creates a versioned record containing both take states and the exact
deliveries. It fsyncs the file and parent directory before returning. Only
then may the caller call `retry_pending` to send those saved deliveries.
Retry never receives or infers; a failed send leaves the same file and keys.
After a restart, call `recover_pending` if the pending file exists, and
`prepare_tick` only if it does not. It finishes an interrupted save with the
same text and asks no model again.
`prepare_tick` checks for room before it receives or infers: a saved take holds
at most 1 MiB, and `reserve` (64 KiB unless given) must still be free. That saves
a model call whose answer could not be kept. It does **not** make a long story
fit: one that adds 12,000 characters per tick still ends after about 80 ticks.
Do not prepare the next tick until this one is settled. The injected
`settle_pending` path requires one trusted, durable sink receipt per saved
delivery, each binding its stable key to the SHA-256 of the canonical channel
and record bytes. An uncertain send or callback return is not a receipt: retry
the identical pending deliveries or query the sink before settling. Settlement
atomically creates a `.settled` sidecar bound to the pending bytes. A separate
source/run/tick election index blocks a second election under another filename
in that directory; prior settlement and the exact saved `after` take are checked
before the next tick. These records remain as local custody, with no
delete/archive API. On reopen,
`retry_pending` validates a settled record and returns the saved take without
sending again. A real sink **must deduplicate**
`thornfield.delivery.v1:sha256:...` keys and reject the same key with different
payload bytes. Keys bind exact source identity, run, tick and output index;
they do not depend on generated text. `load_pending` refuses changed invocation
bindings, source, run, tick,
corrupt bytes and inconsistent saved take/delivery data before any send.
The envelope SHA-256 detects accidental corruption, not malicious replacement
by someone with write access to the pending file. Keep that file in a protected
local state directory. The local settlement record is not proof that an actual
sink durably accepted the bytes; that adapter and its receipt contract remain
unimplemented. `local_delivery_sink.py` is only an offline SQLite specimen: it
persists exact payload bytes, permits identical retry, refuses a same-key/
different-bytes conflict, and can be queried after a lost acknowledgement. It
does not implement or prove a Canticle sink. This prototype has no transport,
authorization service,
scheduler, or live encounter. Run
`python3 tests/story-player/test_pending_tick.py -v`.

The offline `drive_local_pending` specimen exercises the caller boundary:
it reopens pending custody, asks the SQLite sink for an exact stored-payload
receipt before attempting a put, settles only after all receipts match, and
does not contact the sink again after valid settlement. A lost acknowledgement
is recovered by lookup after reopening the SQLite file. This is still local
proof only; it does not make Canticle's current outbox a durable TX1 sink.

`timeline.py` adds a separate, exact-byte `thornfield.timeline.v1` source with
named `listen` and `sing` streams and integer ticks. A caller explicitly
advances each tick, supplies authorized listen-in records, and provides the
inference function. That function receives one model-facing frame containing
current input, authored cues, and prior emissions; it returns records on any
declared sing-out streams. The same tick can emit several views of one event
(for example, a character's action and the changing smoke in a kitchen).
The source can also declare initial facts and choice junctures. Each juncture
names a listen-in stream, offered options, a default for no answer, and the
resulting fact value. A vote or default updates the shared facts *before* both
sing-out views at that tick; a saved take replays the elected input, and later
ticks reconstruct the same fact state. Invalid or duplicate votes refuse before
inference. The test exercises a kitchen-window vote, the no-answer default,
both outputs, and save/reopen continuation. The authored record is separate
from the input/output take, so a new take need not rewrite the source.
Takes save and reopen their exact elected input/output records without
inference. The test exercises two outputs, a later controller input, source
binding, wrong-direction refusal and save/reopen at this boundary. Run
`python3 tests/story-player/test_timeline.py -v`.

This is **not** a real-time clock, game-controller transport, model provider,
Canticle delivery, or evidence of model encounter. Stream declarations are
data, not permissions; a caller must authorize actual listening and sending.
Facts and choices reach the inference boundary as data; this prototype does
not prove that arbitrary model prose obeys them. The caller must validate or
constrain semantic outputs before external emission. MP3 is not part of this
timeline contract or required for native I/O.

`audio_observation.py` is a first bounded media path: decode exact MP3 bytes
with ffmpeg, measure four-second dynamics/spectral-centroid bins, and render
those measurements as a source-bound text record that a timeline may elect to
listen to. The model-facing test generates a real MP3, decodes it, and passes
the derived record into a timeline frame. This is **signal analysis**, not a
transcript, semantic sound recognition or raw-audio model input. It cannot tell
birds from rain; that limitation is explicit rather than filled by invention.
Run `python3 tests/story-player/test_audio_observation.py -v` (requires ffmpeg
and NumPy). A future audio-capable route could deliver the original bytes
instead, with a distinct encounter receipt.
The test includes Elliott's immutable 18-specimen/19-invocation byte corpus
(`tests/story-player/fixtures/elliott-story-conformance-20261125.tar.gz`,
SHA256 `f865e53f483b0a2e847cb7673559f0a0cc0755e7079008ef18751cd67dca386c`).
It checks the exact bytes and digest of every specimen, reader refusals, and
distinct content-addressed IDs for semantically equal but differently formatted
source. That is reader conformance, not MV2 extraction or live playback acceptance.
