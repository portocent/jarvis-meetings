# tools/

Scripts that sit next to the `jarvis` package. Run them from the repo root
with the venv's Python, e.g. `.venv/bin/python tools/doctor.py`.

## Used by Jarvis

| Script | What it does |
|---|---|
| `run_whisperx.py` | The transcription runner Jarvis starts as a subprocess: ASR, word alignment and speaker diarization for one session. |
| `asr_qwen3.py` | Transcribes a WAV with Qwen3-ASR (the default ASR) into WhisperX-style segments. |
| `asr_parakeet.py` | The same with NVIDIA Parakeet TDT 0.6B v3 (optional ASR). |
| `align_qwen3.py` | Word timings with Qwen3-ForcedAligner instead of wav2vec2 (`run_whisperx.py --aligner qwen3`). |
| `doctor.py` | Checks that an installation is ready to run: uv, Python, the venv, the audio and ML libraries, the GPU, the Hugging Face token and model access, audio capture. |
| `jarvis_audio_helper.swift` | macOS helper that routes system audio for recording. |

## Used by the `organize-vault` skill

| Script | What it does |
|---|---|
| `workstreams.py` | Lists meeting workstreams and assigns sessions to them (`metadata.workstream`). |
| `rebuild_topic_synthesis.py` | Rewrites a topic's synthesis from scratch, from its real meetings. |

## Bench and evaluations

| Script | What it does |
|---|---|
| `eval_bench.py` | The measurement bench: WER, DER and WDER on whole AMI meetings (`docs/bench/results.tsv`). |
| `eval_ami.py` | WER on AMI, the corpus with human reference transcripts. |
| `eval_transcription.py` | Quality metrics for your stored sessions (no references needed). |
| `eval_voiceid_enrollment.py` | How the number of reference clips changes speaker matching. |
| `eval_voiceid_loo.py` | Leave-one-session-out evaluation of the voice fingerprint store. |
| `eval_voiceid_selection.py` | Compares ways of choosing the clips for a voice fingerprint. |
| `names_check.py` | How each ASR writes the names of your people, on your own meetings. |
| `silver_reference.py` | A "silver" reference transcript from a Gemini audio model, to score ASR without human references. |
| `compare_llm.py` | Compares LLM models on the real summarize pipeline. |
| `compare_models.py` | Compares the transcription of one audio across Whisper sizes. |
