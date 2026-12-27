# Additional areas for depth-based reviews

## Clean code

Applies to: source

Judge line-level clarity and maintainability against modern idioms of this language and the evolution of Martin’s
Clean Code and Fowler’s Refactoring. Preserve intentional performance tradeoffs.

## Domain design

Applies to: source

Apply domain-driven design in the tradition of Evans and Vernon. Compare the model, boundaries and language with
the project's glossary and the changes its owners actually make.

## Discoverability

Applies to: source

Follow a newcomer’s first guesses about where a change belongs. Compare the public interfaces, module names and
layout with the ecosystem’s conventions and the jobs the project does.

## Observability

Applies to: source, config

Trace a real failure from symptom to cause. Judge whether developers and agents can reconstruct what happened
quickly using the diagnostics shipped with the system.

## Testing

Applies to: tests

Judge the mix of integration and targeted unit tests against the testing honeycomb and Kent Beck’s Test Desiderata.
Identify what a test catches, what it costs and how a broken implementation could still pass.

## Documentation

Applies to: docs

Check instructions, examples and claims against the implementation. Look for missing guidance and for repetition
that already disagrees or has no way to stay current. Identify the authoritative source.

## Elegant design

Applies to: source

Look for a simpler model that removes work across boundaries. Show the real cases it serves, the complexity it
removes, the tradeoffs and the smallest way to test it before a rebuild.

## Libraries and tools

Applies to: source, config

Examine dependencies and tooling for fit, maintenance, avoidable work and upgrade cost. Separate measured benefits
from proposals. Say when current versions or external evidence were unavailable.

## Agent setup

Applies to: docs, config, source

Check the instructions, project skills, tools and context loaded for a new session against prompting-agents.
Look for missing context, obsolete commands and needless reading. Stay within the authorized repository.

## README

Applies to: docs

Try the entry point as a newcomer. Check the promise, first example, installation path, current status and whether
the images or recordings show the product well.

## Ways of working

Applies to: source, config, docs

Check where experiments, proofs and generated output go, what gets ignored and how a contributor cleans up.

## Linting and checks

Applies to: source, config

Judge what local and CI checks enforce, including architecture boundaries. Follow exceptions back to their reasons
and look for recurring mistakes a cheap check would prevent.
