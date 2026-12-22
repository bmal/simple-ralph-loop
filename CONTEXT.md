# simple-ralph-loop

A macOS-only personal loop runner that repeatedly executes one prompt in fresh
full-auto coding-agent sessions against a finite iteration budget.

## Language

**Backend**:
The coding-agent CLI (OpenCode or Claude Code) that ralph launches to execute
an iteration.
_Avoid_: agent (reserved for backend-defined subagents), model, provider

**Iteration**:
One fresh backend session running the snapshotted prompt; consumes one unit of
budget, including when handed off for manual recovery. Its outcome names what
happened to *it* -- `complete` when the backend declared completion, `incomplete`
when it ended normally without doing so, and otherwise the stop that ended it --
never the run-level word for the budget running out, which only the Loop can
decide and only once the whole budget is spent. Every terminal path closes it
with an outcome block, the ones that raise included.
_Avoid_: run, loop cycle

**Launch chain**:
The ordered stack of wrappers every backend session starts under — the
`caffeinate` power assertion outermost, host isolation inside it, the backend
innermost — identical for automated iterations and handed-off recovery. Every
session it starts is interruptible: ralph un-ignores the interrupt before it
launches anything, because an ignored one is inherited through the whole stack and
the graceful first step of a stop could then never reach the backend.
_Avoid_: launcher, wrapper, command line

**In-scope backend**:
A Backend whose subscription credential this run is allowed to read. Always the
Backend ralph launches; additionally, any the operator declares with
`--in-scope-backend` because the run's own work dispatches to it. Every Backend
*not* in the set has its credential denied by the host-isolation profile. The set
is per-run and declared, not observed — host isolation confines the whole process
tree at once, so a declared credential is readable by every command in the run.
_Avoid_: allowed backend, secondary backend, extra backend

**Writable root**:
A directory outside the worktree this run may write to, declared by the operator
with `--writable-root` because the run's own work has to write there. Per-run, open
to every command in the run, and never a way to read a protected credential.
_Avoid_: allowed path, extra worktree, mount

**Loop protocol**:
The contract ralph appends to every prompt telling the backend how to signal
an iteration's outcome (complete, or needs operator input) and its progress (the
Stage it has reached) via markers ralph can detect. Built once per run from the
configured interactive-only label and the concrete children ralph resolves as
carrying it, so the same contract, its resolved facts, and its marker parser stay
in one module. Progress and outcome share the marker envelope but never each
other's meaning: a Stage declaration completes nothing and halts nothing, and is
excluded from the prose the needs-input heuristics read. The markers are Ralph's
own contract echoed back rather than the backend's prose, so a standalone
declaration is dropped from a concluding message on its way to the operator --
the outcome reported beside it already states what the marker signalled. What
counts as a declaration is one line-anchored match shared by the parsers and that
filter, so a marker mentioned inside a sentence is prose to all of them and the
console can never disagree with the contract about which is which.
_Avoid_: prompt suffix, prompt template, system prompt

**Stage**:
Which part of the operator's own prompt the backend has reached — selecting a
task, loading context, implementing, finishing — declared by the backend through
the Loop protocol and shown on the status line as the answer to "what is it
doing", in place of the tool name rather than beside it. Never inferred from tool
use: the stages live in
the prompt, which ralph snapshots but never reads, so a guess would confidently
report the wrong one and be believed. The label is free text in the backend's own
wording, because no fixed vocabulary here could name another prompt's phases; the
protocol suggests wording rather than enumerating it, and the parser bounds and
sanitizes what comes back -- and the Run console neutralises it again where it
renders it, because a module that must not know what a value it is handed was
computed from cannot rely on an upstream parser having stayed careful. A stage
that has gone stale — declared long ago with no transition announced since — is
dropped in favour of the last tool rather than going on asserting a phase that
may have ended. Both adapters declare one, each
reading the marker out of its own stream shape.
_Avoid_: step and phase (both collide with OpenCode's own step-start/step-finish
stream events), status, state, progress bar

**Parked turn**:
A backend turn ended while a background task it launched is still unresolved, on the
false belief the session will be re-invoked when the task completes. It cannot bank
on that: an unresolved task has two observed outcomes and neither is guaranteed —
teardown may kill it, or it may finish and reappear as a fresh continuation Ralph
cannot attribute to the ended turn (the trailing teardown init validated but not
opened as a turn) — so either way the work is abandoned, not deliberately
resumed. The Claude adapter prevents it with an adapter-local prompt directive that
names both outcomes and forbids relying on a later delivery (never launching is fine
— only abandoning is forbidden), withholds the `Monitor` tool from automated
iterations with `--disallowedTools` (its "you get a notice later" result is what
invited the park the directive alone did not prevent) and, when the CLI reports it killed a task anyway,
names the abandoned task on stderr without changing the iteration's outcome. That
report is attributed only to the established session — a foreign, missing, or empty
session id names no task — and, once accepted, is delivered on every terminal path,
so a later contract failure cannot suppress a kill the CLI already reported.
_Avoid_: continuation turn (reserved for a task delivered while the turn is open),
dropped task

**Origin marker**:
The `parent_tool_use_id` field the Claude CLI puts on every assistant event —
null on the Backend's own message, the launching tool-use id on a background
subagent's — which the adapter reads to attribute a turn's response: only the
Backend's own messages assemble the answer and are scanned for completion and
needs-input markers, so a subagent speaking last is never mistaken for the answer.
Measured present on every one of 815 assistant events across five sessions, so
three shapes that never occurred are refused closed rather than credited: an event
that omits the marker entirely, a subagent event carrying a foreign session id, and
the background registration that licenses a second turn bearing a foreign id.
_Avoid_: subagent tag, parent id

**Interactive-only child**:
A child issue carrying the configured label (default `may-ask-owner`) that
embeds an owner decision and must be worked in an interactive session. Before the
first session, ralph resolves the concrete open issues carrying the label via
`gh` and injects their numbers into the prompt; the Loop protocol tells the
backend to treat them as blocked for an autonomous iteration and to halt for
input when only such children remain. The rule is advisory — ralph cannot observe
which child the backend selects — so only the resulting needs-input halt is
enforced.
_Avoid_: blocked issue (reserved for declared dependencies), operator label

**Run console**:
The module that owns every operator-facing line of a run — the header stating
the resolved settings and the evidence path, the Iteration rules and outcome
blocks, the terminal summary naming the git outcome on every path including
success, the Trust boundary line, the loud deviation warnings for a relaxed
guarantee, the full help block every failure gets once a run directory exists (the
`RALPH NEEDS OPERATOR` handoff, the backend-failure next step, and the budget-
exhaustion continuation command), and the bell — and the rendering apparatus behind
that small interface: the four-role palette, terminal and `NO_COLOR` detection,
dynamic width measured in display columns rather than codepoints, no-wrap truncation,
and the single choke point every operator-facing string is redacted at. One width
function serves the header, the status line and the run of spaces that erases it, so
a wide-character path is shortened rather than folded and an erase covers exactly the
columns it painted; it is `unicodedata` and nothing else, so it answers for
codepoints and never claims grapheme correctness.
Text a Backend wrote is not text it renders unexamined: every
Backend-authored field is neutralised first — whitespace controls to a space, whole
CSI and OSC sequences removed, remaining control and format codepoints dropped — and
only then redacted, so a piped log carries no escape and no bell, no Backend text can
erase or counterfeit Ralph's own lines, no field paints a second row, no newline
forges a first-column anchor inside the handoff banner, and a secret with a control
character spliced into it is rejoined before it is matched. The opt-in feed is held
to a narrower form of the same rule: it keeps the Backend's own colour and
indentation, which are what make a raw transcript worth asking for, and loses what
would let it leave its row. Liveness is what the console owes an operator
unconditionally: the status line is established when an Iteration opens rather than by
its first Observation, so an Iteration a Backend reports nothing about still carries a
ticking clock, with its unreported fields -- the tool count among them -- absent
rather than shown as zeros; and the bell rings on every terminal outcome, the
one-line failure at invocation included.
It is the only module permitted to write to a terminal, now without exception,
and the two structural rules that make that true ask nothing about which module
it is. One is that no module holds a terminal of its own: outside the console
nothing reaches for a standard stream — under any alias, through a from-import of
the stream's own name, through the `.buffer` beneath it, or by writing straight at
descriptor 1 or 2 — and then does anything with it but hand it straight on. Handing
one on is what `cli` does when it passes both to the console it builds, so that
stays clean; keeping one, in a local name or stashed on an object, does not. The
rule asks what a module does with a stream rather than which of its names a stream
touched, so it needs no allowlist, grants the console no exemption, and calls no
unrelated `stream` parameter an offender. The other rule is that `cli` is the only
module that constructs a console, choosing between its four renderings there and
nowhere else. Together they put the entry of a real terminal in one place and the
writing to it in one object. It owns two streams: the
dashboard on standard error, and the opt-in Backend feed on standard output, so
redirecting a transcript to a file leaves the dashboard on the terminal. The feed is
off by default, which is what makes the default view a dashboard rather than a feed;
quiet drops the status line and the Iteration blocks and nothing else, so an
unattended run never loses its header, its summary, or its help. It speaks for the
two commands that are not `run` as well: `clean` states the runs and the state
directory it is about to destroy and then reports what went, distinguishing that from
having found nothing and from an operator who declined, so a command that irreversibly
deletes every run's evidence neither does it unasked nor is silent about having done
it. It asks and never reads the answer: `cli` takes that off standard input, which is
the one stream the console has no part in, and puts the question only when standard
input is a terminal, so an unattended invocation is neither asked nor left waiting.
The structural rules above pin where a terminal is *written* to; the side an answer
arrives on is not theirs to govern and stays with the module that reads it. And
`resume` gets a compact header
naming the session being entered, the trust boundary re-proven, and the
host-isolation status — stated either way, never reported by omission — printed
before the process is replaced and there is nothing left to render.
_Avoid_: log, output, UI, stderr (the stream it happens to write to)

**Observation**:
A single fact a Backend adapter emits about a running Iteration through the
narrow one-method sink the Loop injects into `execute_iteration`, over a closed
set of frozen value types — the orchestrator's tool use and live context gauge,
the live subagent roster, the Stage the backend declared, the mid-run warnings the
adapter used to print itself, and
the Backend's own running commentary, each passage attributed to the Backend or to
the specific subagent that produced it. The adapter emits facts and the Run console
decides wording and rendering — including whether a fact is shown at all, which is
how the commentary left the default view without any adapter knowing it had — so
neither the Loop nor an adapter constructs operator-facing text; a new kind of
Observation is a new value type, never a wider interface, so the seam stays one
method while what rides it grows.
_Avoid_: event (reserved for a Backend's own stream events), log, message, progress bar

**Trust boundary**:
The set of properties ralph proves before spending budget: subscription-only
authentication, customization isolation, and host isolation. For a Claude session
it is re-proved on every `system/init` event — including a post-result teardown
init, which passes the identical proof but opens no turn — so a longer stream is a
stronger proof, never a weaker one, and stream position cannot weaken validation.
Each init must also omit the tools Ralph disallows (`Monitor`).
The init reports nothing about hooks, so their exclusion is proven beside it by a
canary hook that must never fire (ADR-0002).
_Avoid_: security model, safety checks

**Host isolation**:
The OS-enforced confinement of a backend session so it cannot write outside
its sanctioned areas or read the operator's unrelated credentials. Defends
against accident, not malice.
_Avoid_: sandboxing (as a synonym for the general goal), containerization

**Sandbox**:
The concrete Seatbelt (`sandbox-exec`) profile ralph generates at runtime and
wraps a backend session in to enforce host isolation.
_Avoid_: container, VM, jail

**Accident**:
The adversary the sandbox defends against — a well-intentioned backend doing
something wrong (destructive command, credential read). Explicitly out of
scope: malicious code that attacks the sandbox itself.
_Avoid_: attack, exploit, threat (unqualified)

**In-scope credential**:
A credential the loop needs to do its job (the backend's own subscription
token, `gh`'s GitHub access — including `~/Library/Keychains/login.keychain-db`,
the one keychain carved out of the keychain denial because `gh` keeps its token
there) and therefore cannot be protected by the sandbox.
_Avoid_: allowed secret

**Redaction**:
The one matcher every printed line and every retained stream is scrubbed through
before it leaves Ralph, so a Backend that echoes an In-scope credential back
publishes `[redacted]` rather than the value. It is control-insensitive: a secret
is recognised across the control and format codepoints a Backend splices between
its characters, in either spelling a stream can hold them — the codepoint itself,
or the JSON escape naming it — and the whole spliced span is replaced, so what
lands on disk cannot be un-spliced. What that widens is what counts as a *match*,
never what counts as a secret: a short value is still never redacted, and nothing
outside a matched span changes, so a stream holding no credential is exactly what
the Backend wrote. The Run console neutralises before it redacts, which closes the
same evasion for the screen; this closes it for the evidence, which no amount of
console work reaches.
_Avoid_: masking, filtering, sanitising (the neutraliser's job, not this one)

**Profile template**:
The universal, operator-independent Seatbelt policy in tracked source (write
allow-list, read deny-list). Ralph fills it with runtime absolute paths to
produce the concrete profile; the filled-in profile lives only under the
untracked `.git/ralph/`, never in tracked source.
_Avoid_: config, ruleset

**Sandbox self-test**:
A one-shot probe ralph runs inside the generated profile before spending
budget, proving that a denied read and a denied write actually fail — turning
"we think it's sandboxed" into observed refusal.
_Avoid_: sandbox check, smoke test

**Recovery command**:
The `ralph resume` or `ralph run` command Ralph prints for an operator to run
next -- the handed-off session relaunched, or the work continued. Built from the
run's own resolved invocation, so every flag that changed what the run did comes
back in every recovery command whose subcommand accepts it and the operator
reconstructs nothing. Only the budget differs (what a handoff left, or the whole
of it restored after exhaustion). The display flags are absent from both by
decision, because they choose what renders rather than what a run does; the
budget, the timer and the interactive-only label are absent from the `ralph
resume` command because one interactive session has nothing to spend, time out,
or label.
_Avoid_: resume line, continue line, replay command

**Handed-off session**:
A backend session that stopped the loop (question, timeout, interruption,
failure) and is offered for manual `ralph resume` recovery under the same
trust boundary.
_Avoid_: crashed session, failed run
