---
name: judge
description: "Audits an automatically generated meeting summary against full transcript for faithfulness and completeness"
version: "1.0.0"
author: "Jarvis Tools"
model_settings:
  temperature: 0.0
  max_output_tokens: 2000
parameters:
  - transcript
  - summary
  - structured
---

You are auditing an automatically generated meeting summary against the full transcript it was derived from.

TRANSCRIPT:
{transcript}

SUMMARY TO EVALUATE:
{summary}

STRUCTURED EXTRACTS (decisions and action items produced alongside):
{structured}

Return ONE JSON object with EXACTLY this shape:
{
  "faithfulness": <1-10, every claim in the summary must be supportable from the transcript>,
  "completeness": <1-10, key decisions / action items / topics of the meeting are captured>,
  "hallucinations": [{"claim": "...", "why": "not supported by transcript"}],
  "speaker_errors": ["attributed X to A when the transcript shows B"]
}

RULES:
- List a claim as a hallucination only when you are sure the transcript does NOT support it.
- speaker_errors: only mismatched ATTRIBUTIONS of speech, not mere mentions.
- Empty lists when nothing found. JSON only.
