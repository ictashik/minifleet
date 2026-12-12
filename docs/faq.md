# FAQ

Answers to questions that come up once the pool works. They are opinions backed by the numbers of the
[reference setup](../README.md#numbers-from-the-reference-setup), as of December 2026.

## Should I use vLLM instead of Ollama?

**Probably not yet, for one user and a coding agent.** We have not run vLLM ourselves, so this is reasoning from our
own measurements and from published reports, which are linked at the end.

First, a correction to the question: Ollama here is mostly llama.cpp's `llama-server` plus model management. The
real comparison is vLLM against llama.cpp.

**What vLLM does well:**
- Continuous batching, so total throughput keeps rising with concurrency. One published test found vLLM at 2.8-4.4
  times llama.cpp's total throughput at 64 concurrent requests on the same GPU. Both were about equal with one
  request at a time.
- Prefix caching by block, so many conversations can keep their prompts warm at once.
- A metrics endpoint, a tokenizer endpoint, and it honours the output limit (see
  [the field notes](lessons.md#ollama-ignores-max_completion_tokens)).

**Why we stay on llama.cpp:**
- **Our concurrency is low.** On the reference controller (4 slots) three or more slots were busy only 3.7% of the
  time. At one to four requests the engines are close.
- **One file everywhere.** minifleet moves conversations between machines, and Apple silicon Macs can't run
  vLLM, to our knowledge. One GGUF on every machine keeps answers consistent; a different quantization on the
  controller would not.
- **The GB10 (DGX Spark) was rough in mid-2026.** vLLM's own post says to use builds validated for that chip.
  Forum reports describe kernel bugs and 4-bit formats that were no faster than AWQ there. Check the current state.
- **Model support and memory.** A new model architecture may not be supported yet, and vLLM reserves its share
  of GPU memory up front, which matters on a machine that also runs your projects.

**If you want to test it:** run it on its own port and add it as another backend. Measure concurrency 1, 2 and 4,
alternating conversations (for the cache), and a fixed set of questions for quality. Move only if the total
throughput at four slots is at least 1.5 times higher and the answers match.

## Should I split prompt reading and writing across machines?

**No, not at this scale.** Splitting "prefill" and "decode" (disaggregated serving) means one machine reads the
prompt, ships the resulting KV cache to another, and that one writes the answer. It pays off when reading and
writing interfere on one machine, at high volume, over a very fast link.

- **There is little interference to remove.** Reading was 4% of the controller's busy time and 16% of the
  Macs' ([field notes](lessons.md#reading-is-a-small-part-of-the-busy-time)).
- **The cache has to move.** A 50k-token conversation's cache is gigabytes. Published guides say cross-node
  setups need RDMA-class links, that commodity Ethernet often cancels the gain, and that short outputs and short
  prompts are a poor fit.
- **There is no standard handoff between two llama.cpp servers**, and Macs and a GPU box differ in memory
  and cache settings.

What the router does instead gets most of the benefit with no cache transfer: it sends *big* requests to the
machine that reads faster and writes faster, and keeps small ones where they are.

Revisit it if you link two GPU boxes with a 100-200 Gb/s direct connection and your traffic is long outputs at
high concurrency.

## Sources

- [vLLM on the DGX Spark](https://vllm.ai/blog/2026-06-01-vllm-dgx-spark) (vLLM blog)
- [vLLM on GB10, MXFP4 slower than SGLang and llama.cpp](https://forums.developer.nvidia.com/t/vllm-on-gb10-gpt-oss-120b-mxfp4-slower-than-sglang-llama-cpp-what-s-missing/356651) (NVIDIA forum)
- [vLLM or llama.cpp: choosing an engine](https://developers.redhat.com/articles/2025/09/30/vllm-or-llamacpp-choosing-right-llm-inference-engine-your-use-case) (Red Hat)
- [Taking vLLM apart: a practical guide to disaggregated serving](https://vllm.ai/blog/2026-09-29-disaggregated-serving-guide) (vLLM blog)
- [DistServe: disaggregating prefill and decoding](https://arxiv.org/pdf/2401.09670) (paper)
