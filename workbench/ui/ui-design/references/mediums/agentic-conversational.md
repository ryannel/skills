# Agentic, conversational and voice interfaces

Chat, voice, inline copilots and autonomous background agents replace fixed deterministic screens with probabilistic, mixed-initiative turns. Combine Eric Horvitz's *Principles of Mixed-Initiative User Interfaces* (CHI 1999) and Saleema Amershi et al.'s *Guidelines for Human-AI Interaction* (CHI 2019) with modern tool-using agent patterns: bounded autonomy, live steerability, inspectable provenance and structured artifacts.

## How to approach it

**Match autonomy and friction to blast radius.** Read-only lookups, drafts and local reversible edits should run without nagging permission prompts (Raskin's monotony and undo rule). Actions with external or irreversible blast radius—sending messages, spending money, mutating production data, deleting unrecoverable state—surface a compact preview of *exact target, parameters and consequence* right at the approval gate.

**Show live state, and stay interruptible.** Silence past one second looks wedged. Stream meaningful phase updates (what is being searched, edited or waited on, not raw token noise), let the user steer, pause or cancel cleanly mid-run without corrupting workspace state, and support barge-in and quick repair when a voice or chat turn mishears intent.

**Structured artifacts over walls of chat prose.** Conversation suits ambiguous intent and negotiation; it is a poor display for tables, diffs, plans, multi-field configuration or repeatable controls. Render structured results as scannable artifacts, cards, diffs or direct-manipulation controls beside or inline with the thread, and let the user edit an item directly when pointing is faster than describing it in words.

**Provenance, calibrated uncertainty and graceful degradation.** Tie claims to clickable sources, files, timestamps or tool outputs so users can verify without re-doing the work. When confidence is low (Horvitz's uncertainty principle), narrow the action or offer two concrete interpretations rather than guessing silently or failing flatly.

## When these pull apart

User control and truthful provenance beat conversational charm: an agent that states plainly what failed or remained unchecked earns trust that fluent bluffing destroys. Reversibility (staging a diff, draft or undoable commit) beats pre-action confirmation dialogs whenever the underlying system can roll back cleanly.

## What you can settle, and what needs a person

You can test latency to first visible feedback, mid-stream cancellation cleanup, source link resolution, blast-radius preview accuracy and transcript compactness across multi-turn transcripts. Tone naturalness, whether proactive interventions help or interrupt concentration, and voice turn-taking rhythm require human sessions.
