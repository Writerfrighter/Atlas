
import argparse
import sys
import time
from pathlib import Path

from rag_pipeline import (
    build_bm25_index,
    explicit_rule_id,
    load_rule_records,
    retrieve_rules,
    rerank_with_ollama,
    sync_vector_index,
    validate_answer,
)


# ============================================================
# SPEED TEST CONFIGURATION
# ============================================================

MODEL = "qwen2.5:3b"
EMBED_MODEL = "nomic-embed-text:latest"

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "biobuzz_db"
COLLECTION_NAME = "biobuzz_rules"
RULES_PATH = ROOT / "biobuzz_rules.json"
PDF_PATH = ROOT / "BIOBUZZ_Competition_Manual_TU01.pdf"
TOP_K = 3
CANDIDATE_LIMIT = 10
KEEP_ALIVE = "30m"

NUM_CTX = 4096
NUM_PREDICT = 300


def main():
    parser = argparse.ArgumentParser(description="Ask the FTC rule manual.")
    parser.add_argument("question", nargs="?")
    parser.add_argument(
        "--rerank",
        action="store_true",
        help="rerank hybrid candidates with the local Ollama model",
    )
    parser.add_argument(
        "--rebuild-index",
        action="store_true",
        help="re-embed all rule records in the local Chroma database",
    )
    args = parser.parse_args()
    question = args.question or input("What is your question? ")

    try:
        import ollama
    except ImportError:
        parser.error("Install Ollama's Python client with: python -m pip install ollama")

    total_start = time.perf_counter()

    print("=" * 60)
    print("FTC RULEBOT - HYBRID RAG")
    print("=" * 60)
    print(f"Model: {MODEL}")
    print(f"Question: {question}")
    print(f"Rules selected: {TOP_K}")
    print(
        "Local reranker: "
        f"{'enabled' if args.rerank else 'disabled'}"
    )
    print(f"Context window: {NUM_CTX}")
    print(f"Maximum generated tokens: {NUM_PREDICT}")
    print()

    # 1. Connect to Ollama
    start = time.perf_counter()

    try:
        client = ollama.Client(host="http://localhost:11434")
        client.list()
    except Exception as error:
        print(f"[ERROR] Ollama connection failed: {error}")
        sys.exit(1)

    print(f"Ollama connection:       {time.perf_counter() - start:.3f} s")

    records = load_rule_records(RULES_PATH, manual_version=PDF_PATH.name)
    direct_id = explicit_rule_id(question)
    bm25_index = None if direct_id else build_bm25_index(records)

    # 2. Refresh the semantic index only when the structured manual changes.
    start = time.perf_counter()
    collection = None
    if not direct_id:
        collection, index_updated = sync_vector_index(
            records,
            DB_PATH,
            COLLECTION_NAME,
            client,
            EMBED_MODEL,
            force=args.rebuild_index,
        )
        print(
            f"Vector index: {'refreshed' if index_updated else 'current'} "
            f"({collection.count()} rules) in {time.perf_counter() - start:.3f} s"
        )
    else:
        print(f"Exact rule route: {direct_id}")

    retrieval_start = time.perf_counter()
    reranker = (
        lambda query, candidates: rerank_with_ollama(
            query, candidates, client, MODEL
        )
        if args.rerank
        else None
    )
    try:
        evidence, used_exact_lookup = retrieve_rules(
            question,
            records,
            bm25_index,
            collection,
            client,
            EMBED_MODEL,
            top_k=TOP_K,
            candidate_limit=CANDIDATE_LIMIT,
            reranker=reranker,
        )
    except (RuntimeError, ValueError) as error:
        print(f"[ERROR] Retrieval failed: {error}")
        sys.exit(1)
    route = "exact rule lookup" if used_exact_lookup else "BM25 + semantic search"
    print(f"Retrieval route:         {route}")
    print(f"Hybrid retrieval:       {time.perf_counter() - retrieval_start:.3f} s")

    if not evidence:
        print("[ERROR] No matching rule was found.")
        sys.exit(1)

    context_parts = []
    print("\nRetrieved evidence:")
    for record in evidence:
        page_link = f"{PDF_PATH.as_uri()}#page={record['pdf_page']}"
        source = (
            f'{record["rule"]} | PDF page {record["pdf_page"]} '
            f'| manual {record["version"]} | {page_link}'
        )
        if record.get("referenced_by"):
            source += f' | referenced by {record["referenced_by"]}'
        print(f"\n{source}\n{record['text']}")
        context_parts.append(f"{source}\n{record['text']}")

    # 5. Use a minimal prompt
    context = "\n".join(context_parts)

    prompt = (
        "Answer using only the supplied FTC rule text. Preserve important "
        "conditions, cite rule IDs, and do not invent quotations or citations. "
        "If the evidence is insufficient, say so.\n"
        f"{context}\n"
        f"Question: {question}\n"
        f"Answer:"
    )

    print("\n" + "-" * 60)
    print(f"Prompt characters:       {len(prompt)}")
    print(f"Prompt words:            {len(prompt.split())}")
    print("-" * 60)

    # 6. Generate the answer and measure timings
    print("\nAnswer:")

    generation_start = time.perf_counter()
    first_content_time = None
    final_chunk = None
    answer_parts = []

    try:
        stream = client.chat(
            model=MODEL,
            messages=[{"role": "user", "content": prompt}],
            stream=True,
            keep_alive=KEEP_ALIVE,
            options={
                "num_ctx": NUM_CTX,
                "num_predict": NUM_PREDICT,
                "temperature": 0,
            },
        )

        for chunk in stream:
            content = chunk.message.content or ""

            if content and first_content_time is None:
                first_content_time = time.perf_counter()

            if content:
                print(content, end="", flush=True)
                answer_parts.append(content)

            final_chunk = chunk

        generation_end = time.perf_counter()

    except Exception as error:
        print(f"\n[ERROR] Generation failed: {error}")
        sys.exit(1)

    validation_problems = validate_answer("".join(answer_parts), evidence)
    if validation_problems:
        print("\n[WARNING] Evidence validation: " + "; ".join(validation_problems))
    else:
        print("\n[Evidence validation: cited rule IDs and quoted text match retrieved evidence.]")

    print("\n\n" + "-" * 60)
    print("GENERATION DIAGNOSTICS")

    if first_content_time is not None:
        print(
            f"Time to first content:   "
            f"{first_content_time - generation_start:.3f} s"
        )
    else:
        print("Time to first content:   No content received")

    print(
        f"Total generation time:   "
        f"{generation_end - generation_start:.3f} s"
    )

    if final_chunk is not None:
        prompt_tokens = getattr(final_chunk, "prompt_eval_count", None)
        prompt_ns = getattr(final_chunk, "prompt_eval_duration", None)
        output_tokens = getattr(final_chunk, "eval_count", None)
        output_ns = getattr(final_chunk, "eval_duration", None)

        print(f"Prompt tokens:            {prompt_tokens}")
        print(f"Generated tokens:         {output_tokens}")

        if prompt_ns is not None:
            print(f"Prompt evaluation:        {prompt_ns / 1e9:.3f} s")

        if output_ns is not None:
            print(f"Token generation:         {output_ns / 1e9:.3f} s")

        if output_ns and output_tokens:
            print(
                f"Generation speed:        "
                f"{output_tokens / (output_ns / 1e9):.2f} tokens/s"
            )

    print(f"\nTotal benchmark time:    {time.perf_counter() - total_start:.3f} s")
    print("=" * 60)


if __name__ == "__main__":
    main()
