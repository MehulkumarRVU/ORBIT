# P2.1.2 — Local Vision Model Evaluation

**Mode:** Evaluation only. Moondream 1.8B and Qwen2.5-VL 3B were downloaded with approval and evaluated locally. No application source, schema, provider, dependency, or security policy was changed.

**Final phase status:** Closed as evaluation-only. Local vision implementation is deferred; neither model is approved for implementation on the current hardware. Both models remain installed locally and were unloaded after testing.

## Executive result

Moondream completed seven requests on the Intel i5-10210U, entirely on CPU, with poor/inconsistent answers and first-unique-image latencies of **73–83 s**. Qwen2.5-VL loaded onto CPU, but its first 1280×720 image request did not return within roughly **three minutes** while available RAM fell below 0.4 GB. The request was canceled and the model unloaded. No Qwen description or repeated Qwen inference was obtained.

**Recommendation:** reject both candidates for implementation on current evidence. Moondream completed inference but failed description reliability. Qwen2.5-VL created substantially more memory pressure and failed to produce one response within the observed run window. Qwen’s accuracy remains unmeasured; do not infer quality from its catalog claims.

**Feasibility:** Ollama accepted the local Qwen image request and loaded its runner, so image-model compatibility is established. Practical feasibility on this hardware is not established: memory headroom became critically low and no Qwen result arrived before cancellation. Keep provider implementation blocked pending a candidate that passes latency, memory, and representative quality gates.

## Scope and inspected implementation

P2.1.1 captures one user-selected frame, validates a bounded JPEG at the backend, records safe metadata, and discards the image. `backend/app/intelligence/base.py` exposes only the text `AIProvider.generate(messages)` contract; `OllamaProvider.generate()` sends text messages to `/api/chat`. `IntelligenceRouter` can route text to cloud under configured preferences/fallback, so a future image path must use a separate local-only contract and must not inherit automatic cloud fallback.

The P2.1.1 capture endpoint does not decode compressed JPEG pixels. It cannot simply be switched to inference without separately reviewing decode validation, cancellation/time limits, bounded resource use, and tests proving there are no cloud, persistence, agent, or tool paths.

## Pre-download environment

Checked from `C:\Users\kumar\OneDrive\Desktop\Orbit` on 2026-12-30. `HEAD` was `f13d62cf2ba910902642bc30c19eee3c47dcdf21`. The only pre-existing worktree changes were the P2.1.2 evaluation report and PROJECT_STATUS documentation from the preceding evaluation-only pass.

| Check | Before pull |
|---|---:|
| Ollama | `0.40.26` |
| Installed models | `qwen2.5-coder:latest` and `qwen2.5-coder:7b`, same digest `dae161e27b0e`; each 4,683,087,561 bytes |
| Loaded models | None (`ollama ps` empty) |
| Physical RAM | 16,957,923,328 bytes total; 2,970,230,784 bytes available (~2.77 GiB) at the immediate pre-pull check |
| C: disk | 510,858,883,072 bytes total; 75,814,486,016 bytes free (~70.6 GiB) |
| CPU/GPU | Intel Core i5-10210U, 8 logical processors; Intel UHD integrated graphics; no dedicated GPU confirmed |
| Candidate identifier | Exact official/local tag: `moondream:1.8b` |

The official Ollama catalog lists `moondream:1.8b` as a 1.7 GB image-input model, 2K context, requiring Ollama 0.1.33 or newer. The current local Ollama version was above that stated minimum. Compatibility was confirmed in practice by a successful pull and image requests. [Official Moondream catalog](https://ollama.com/library/moondream%3A1.8b)

## Download result

The first evaluation pass pulled only `moondream:1.8b`. The Ollama CLI completed digest verification and reported success. `ollama list` reported digest `55fc3abd3867` and a local model size of **1.7 GB**. Its pull output showed two principal layers of 828 MB and 909 MB plus small metadata layers. C: free space measured 73,067,155,456 bytes after that benchmark and unload, a 2,747,330,560-byte decrease from that pass’s pre-pull snapshot; disk delta may include concurrent system activity and is not attributed entirely to the model. Qwen2.5-VL was evaluated in a later separately approved pass below.

## Benchmark method

- Used Pillow to generate two synthetic 1280×720 JPEGs entirely in memory: a dashboard with large labels/values and an error dialog with large message/button text. No real screen, private information, screenshot file, or external image source was used.
- Sent seven sequential requests directly to `http://127.0.0.1:11434/api/chat`, with `model: moondream:1.8b`, base64 image input, `stream:false`, temperature 0, and a 10-minute keep-alive. Images and prompts were not written to disk, SQLite, audit logs, ORBIT chat, or any cloud provider.
- The first five requests used an 80-token output cap. Two follow-ups used 140 tokens so the prompt could request complete text. Wall latency and Ollama-reported load/prompt-evaluation/generation durations were recorded. RAM was sampled with `psutil`; process RSS/private memory and `ollama ps` were also read while loaded.
- This is a small exploratory check, not a statistically significant quality or performance benchmark. The synthetic large-font labels are easier than dense real screens.

## Results

### Latency

Ollama timings are milliseconds; wall time is measured around the complete HTTP request. The first two rows use distinct images and are the first visual requests for those images. Repeated rows reuse the same in-memory synthetic images.

| # | Input | Wall time | Ollama load | Prompt eval | Generation | Output tokens | Observed result |
|---:|---|---:|---:|---:|---:|---:|---|
| 1 | Dashboard, first request | 83,237 | 6,574 | 61,542 | 14,121 | 80 (configured cap) | Broad layout correct; CPU 18.8%, RAM 64.4%; omitted nav labels and added unshown seconds to sync time |
| 2 | Dialog, first request | 73,074 | 186 | 56,535 | 15,958 | 80 (configured cap) | Recognized sync/local host generally; did not provide exact text/buttons before cap |
| 3 | Dashboard repeat | 15,711 | 81 | 1,727 | 13,399 | 80 (configured cap) | CPU 18.8%, RAM 64.0% or “0.64MB”, 3 tasks; added incorrect unit and omitted nav labels |
| 4 | Dialog repeat | 12,871 | 58 | 1,490 | 10,949 | 66 | Hallucinated `localhost:800000` and “backup”; correctly named Retry and Cancel |
| 5 | Dashboard repeat | 3,793 | 67 | 1,798 | 1,531 | 12 | Short malformed/incomplete text: “urnit system dashboard screen showing system status and tasks.” |
| 6 | Dashboard follow-up | 4,411 | 21 | 1,892 | 2,361 | 19 | Returned `[0.39, 0.43, 0.5, 0.5]` instead of requested screen description |
| 7 | Dialog follow-up | 4,235 | 24 | 1,319 | 2,601 | 19 | Returned `[0.42, 0.41, 0.53, 0.5]` instead of requested dialog transcription |

Warm wall latency improved after the first visual requests, but unique-image prompt evaluation was very slow in the two initial cases. The exact cause of the unusually large first-image prompt-evaluation times was not isolated. The progressively shorter or coordinate-only answers also show that fast warm latency did not mean useful output.

### RAM, processor placement, and unload

| State | Measurement |
|---|---:|
| Immediately before benchmark requests | 3,774,644,224 bytes available physical RAM |
| Lowest sampled available RAM during seven requests | 1,687,277,568 bytes (~1.57 GiB) |
| `ollama ps` while loaded | Moondream `1.3 GB`, `100% CPU`, context 2048, `llamacpp`, `size_vram=0` |
| `llama-server.exe` during inference | 2,436,456,448 bytes RSS; 2,641,862,656 bytes private memory in one snapshot |
| After `ollama stop moondream:1.8b` | `ollama ps` empty; `llama-server.exe` exited; 4,325,134,336 bytes available RAM in the post-stop snapshot |

The runner RSS is not a guaranteed peak; it is a sampled process value. System available RAM varied during the run. Ollama placed the model fully on CPU; Intel UHD was not used. The explicit stop unloaded the model and returned the Ollama process set to the small background app/server processes. Available RAM after stop was higher than before the benchmark, likely reflecting normal system variation; it should not be interpreted as exact reclaimed memory.

### Description quality and stability

All seven requests returned HTTP responses and the Ollama runner remained alive through the sequence. There was no crash or timeout in this small run. Output quality was inconsistent even on the same two generated images:

- The dashboard response found the broad layout and task count but varied in metric precision, invented time detail, omitted navigation labels, and added an incorrect RAM unit.
- The dialog response did not reliably transcribe exact text; one answer changed the port to `800000` and invented a backup reference. The exact button labels were identified once.
- The final two prompts returned numeric coordinate-like strings rather than descriptions. This is a task failure, not a usable localization result.

Therefore the observed mechanical request stability was acceptable for seven local calls, while semantic stability/accuracy was poor. These results do not support reliable OCR, UI troubleshooting, or action guidance.

## Security and scope confirmation

- All requests were sent to the local Ollama loopback API. No cloud provider was called.
- Synthetic images were generated in process memory and not saved. They were not sent through the P2.1.1 API, ORBIT chat, memory, database, agents, or tools.
- No visual output was connected to desktop automation or action execution.
- No application source, database schema, dependency, or security policy was modified. No Code Integrity setting was changed.
- The model remains installed locally for this approved evaluation; it was explicitly unloaded after testing. No model deletion was performed.

## Recommendation and implementation gate

### Qwen2.5-VL 3B run

The exact model tag `qwen2.5vl:3b` was confirmed on the official Ollama catalog and pulled successfully. Ollama reported digest `fb90415cde1e` and 3.2 GB on disk. The installed runtime `0.40.26` loaded the model and accepted image input, confirming runtime compatibility for this request. Qwen was the only newly downloaded model; the already-installed Moondream model was not changed.

The pre-pull snapshot showed 72,912,740,352 bytes free on C: and 3,703,562,240 bytes available RAM. After pull and before inference, C: had 68,255,944,704 bytes free and 2,916,319,232 bytes available. The same in-memory synthetic dashboard image and the same first dashboard prompt used for Moondream were sent directly to `127.0.0.1:11434`, with the same 80-token cap, temperature 0, and 2048 context. No response or Ollama timing JSON arrived. The request was canceled after approximately three minutes while the runner was still consuming CPU and memory.

| Qwen measurement | Observed result |
|---|---:|
| Cold load timing | Not returned. The model appeared loaded by the first status check (~40 s after request start); exact load duration unavailable |
| First inference latency | No response after approximately 3 minutes; client request canceled; latency is censored and not a completed response |
| Repeated inference | Not run; the first request failed to return and host memory headroom was too low |
| RAM before inference | 2,916,319,232 bytes available (~2.72 GiB) |
| Lowest sampled available RAM | 327,438,336 bytes (~312 MiB) |
| Loaded placement | 100% CPU, `size_vram=0`, 2048 context, `llamacpp` runner |
| Loaded model size reported by `ollama ps` | 2.7 GB |
| `llama-server.exe` process sample | ~3.80 GB RSS and ~4.42 GB private memory |
| RAM after explicit unload | 4,059,885,568 bytes available (~3.78 GiB) in a later snapshot |
| Unload | `ollama stop qwen2.5vl:3b` succeeded; `ollama ps` empty; runner exited |
| Image-description quality | Not measured; no model response returned |

The Qwen request used no tool definitions, agent calls, ORBIT API, or automation. Only the synthetic dashboard was submitted; the dialog image and remaining six prompt cases were not sent because the first request was too slow and memory headroom had fallen below 0.4 GB. Repeated Qwen tests were deliberately stopped to avoid sustaining that pressure. There was no observed crash, but one incomplete request is not a stability pass.

### Direct comparison

| Dimension | Moondream 1.8B | Qwen2.5-VL 3B |
|---|---|---|
| Model file reported by Ollama | 1.7 GB | 3.2 GB |
| Cold first unique-image request | 83.2 s dashboard; 73.1 s dialog | No response within ~3 minutes; canceled |
| Warm/repeated requests | 3.8–15.7 s; all returned | Not run |
| Loaded placement | 100% CPU; 1.3 GB `ollama ps` size; 0 VRAM | 100% CPU; 2.7 GB `ollama ps` size; 0 VRAM |
| Sampled runner RSS | ~2.44 GB | ~3.80 GB |
| Minimum available system RAM | ~1.69 GB | ~0.327 GB |
| Description quality | Inconsistent; invented values/text; two coordinate-only responses | Unmeasured; no completed response |
| Unload | Successful | Successful after cancellation |

The measurements are from separate sessions and system RAM varied between snapshots. Qwen’s result is nevertheless materially worse for current hardware because it did not complete the first test within the run window and left very little available RAM. It has no measured accuracy result to compare with Moondream.

Moondream is **not recommended** for ORBIT screen description on this hardware. Its 1.3 GB loaded-model report and ~2.44 GB sampled runner RSS were meaningful costs against 16 GB system RAM; first unique-image calls took 73–83 seconds and answers were unreliable. The 2K context and stated model limitations further discourage dense UI transcription.

The official Qwen2.5-VL catalog lists 3.2 GB, 125K context, and image input, with claims about text/layout/chart handling. Those catalog facts did not predict this machine’s measured CPU latency or memory pressure. [Official Qwen2.5-VL 3B catalog](https://ollama.com/library/qwen2.5vl%3A3b)

**Implementation decision:** local image-model compatibility is technically confirmed, but neither tested candidate meets current practical acceptance evidence. Moondream has unreliable output; Qwen did not complete one synthetic screenshot request while consuming most available memory. Do not implement the vision provider yet. Keep the image path isolated from the text router’s cloud fallback and preserve SecurityAuthority/Emergency Stop if a later evaluation passes.

## Sources

- [Ollama Moondream 1.8B catalog](https://ollama.com/library/moondream%3A1.8b) — tag, listed size, context, image support, runtime minimum, and stated limitations.
- [Ollama vision API documentation](https://docs.ollama.com/capabilities/vision) — local `/api/chat` image input format.
- [Ollama FAQ](https://docs.ollama.com/faq) — `ollama ps` processor placement reporting.
- [Ollama Qwen2.5-VL 3B catalog](https://ollama.com/library/qwen2.5vl%3A3b) — untested comparison facts only.
