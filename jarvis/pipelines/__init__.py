"""Post-session pipelines (§5.18+).

This package owns code that runs AFTER the recording/transcription stage
completes — typically reading the session files from disk and producing
new artifacts in the same session folder.

Today: `summarize` (§5.18). Future: indexing into LEANN (§5.19), agent
orchestration (§5.21), etc.
"""
