# Durable extraction drafts

Authorized SillyTavern browsers reserve an extraction using the selected message's
prefix digest and position. The story-memory worker never calls a model and never
stores the full source transcript. It stores only the digest, position, status,
and candidate drafts with their short evidence quotes. The browser submits the
selected excerpt to its current Chat Completion connection after explicit action.
This guarantee is about story-memory storage, not provider retention or logs.

Each profile/chat scope holds at most 64 active draft records and 4,096 total
history entries, including lightweight dismissed tombstones that prevent repeated
automatic requests for the same source position. Completed or dismissed drafts
free active capacity; a new chat has its own budget. There are at most 20 extraction starts
within any rolling 24 hours per scope and three attempts per draft. A running
draft has a 90-second lease. A second tab gets its existing state, but cannot get
the first tab's lease or cause a second extraction. Failed and expired drafts
require explicit retry. Reloading the list does not call a model.

Only drafts matching the currently selected transcript prefix can be retrieved
or reviewed. Editing or switching a swipe suppresses drafts for the old prefix;
switching back can restore their visibility. Other chats and forked timelines
do not share the queue. Dismissing a batch revokes any active leases and clears
candidate content. Rejecting individual drafts preserves their stable indices.

A draft never feeds recall. When a reviewer confirms a candidate, the browser
sends one normal journal append with the stable candidate event ID and
`draft_review: { id, candidate_index }`. The worker verifies the candidate is
still ready, not rejected, still anchored to the selected message, and uses the
same event ID. Only confirmed candidates with their original quote may be
published through the queue (the operator may refine the wording). Review
and event publication commit together or roll back
together. Repeating an identical successful append does not duplicate an event.
These draft controls are workflow guardrails, not account access control: a
SillyTavern account operator can still publish manual confirmed story events.

Run the isolated server tests without a model:
`python tests/semantica-story-memory/test_drafts.py`.
