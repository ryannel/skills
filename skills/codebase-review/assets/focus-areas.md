# Focus areas

Each second-level heading defines a focus area. The planner uses its name for coverage, so renaming it starts
coverage for that area again. The line beginning with `Applies to` can name source, tests, config, docs or data.
The default is source. Depth-based plans also use [additional areas](areas.md) and bundle related work.

A project can replace both lists in `.codebase-review/focus-areas.md` using this format. Architecture and
duplication have dedicated briefs. Use `preview` to check the resulting assignments.

## Correctness

Applies to: source, tests, config

Code that gives the wrong result on an input or state it will meet: a wrong condition or operator, an off-by-one, a
missed case such as empty, zero, negative, missing or very large, wrong units or rounding, a library or API used
against its documented behaviour, state updated in the wrong order. In tests, a test that can't fail, or that checks
something other than what its name says.

## Error handling

Applies to: source

What happens when something fails: an error swallowed, logged and then ignored, or returned as if it were a normal
value; a failure part way through that leaves data or state half-changed; cleanup or rollback that doesn't run; a retry
that repeats a side effect such as a charge or an email; a file, connection or lock that leaks on the error path; an
error message that hides the cause.

## Concurrency

Applies to: source

Code that goes wrong when things happen at once or in another order: a race on shared state, a check-then-act that
isn't atomic, a missing lock, locks taken in an order that can deadlock, async work that is never awaited, a
callback that runs after teardown, a handler that isn't safe to run twice when a message or request is delivered
again. Say which interleaving causes the failure.

## Security

Applies to: source, config

Places where input or a caller that can't be trusted crosses a trust boundary: injection into SQL, shell commands,
file paths, templates or HTML; authentication or authorisation that can be skipped; secrets in code, logs or error
messages; unsafe deserialisation; requests sent to an address an attacker chooses; weak or misused cryptography;
configuration that opens access wider than intended. Say who the attacker is, what they control, and what they gain.

## Data and contracts

Applies to: source, config

Data that crosses a boundary between parts of the system, or between versions of it: a caller and a callee that
disagree on a format, field, unit or null; a schema change or migration that breaks stored data or an older version
still running; validation that lets bad data in; time zones, encodings or number precision lost on the way through;
a public interface changed in a way that breaks its users.

## Performance

Applies to: source

Work that grows badly with real data or load: queries in a loop, nested loops over input that can be large,
caches, queues or buffers with no bound, blocking calls on a request path or an event loop, work repeated that
could be done once. Say how large the input or load has to be before it matters, and leave small constant-factor
savings alone.

## Maintainability

Applies to: source

Code that works today but that the next person is likely to misread or break: a function that does several jobs, or is
too long to hold in mind; a result or a requirement that isn't visible where it is used, such as a value passed through
a global; a name or comment that says something untrue; special cases piled up where one rule would cover them; code
that nothing uses; a behaviour people rely on that no test would catch if it broke. Leave formatting, and anything a
linter reports, alone.
