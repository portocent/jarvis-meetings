"""Post-session pipelines (§5.18+).

This package owns code that runs AFTER the recording/transcription stage
completes — typically reading the session files from disk and producing
new artifacts in the same session folder.

Today: `summarize` (§5.18) and `topic_synthesis`.
"""
