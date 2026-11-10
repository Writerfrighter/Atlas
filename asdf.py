
import sys
import time

import chromadb
import ollama


# ============================================================
# SPEED TEST CONFIGURATION
# ============================================================

MODEL = "qwen2.5:3b"
EMBED_MODEL = "nomic-embed-text:latest"

DB_PATH = "biobuzz_db"
COLLECTION_NAME = "biobuzz_rules"

QUESTION = input("Whats up dawg whats the question ")

NUM_RESULTS = 1
MAX_RULE_CHARS = 700
KEEP_ALIVE = "30m"

NUM_CTX = 2048
NUM_PREDICT = 300


def main():
    total_start = time.perf_counter()

    print("=" * 60)
    print("FTC RULEBOT - SPEED OPTIMIZATION BENCHMARK")
    print("=" * 60)
    print(f"Model: {MODEL}")
    print(f"Question: {QUESTION}")
    print(f"Rules retrieved: {NUM_RESULTS}")
    print(f"Maximum rule characters: {MAX_RULE_CHARS}")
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

    # 2. Open the existing Chroma database
    start = time.perf_counter()

    try:
        db = chromadb.PersistentClient(path=DB_PATH)
        collection = db.get_collection(name=COLLECTION_NAME)
    except Exception as error:
        print(f"[ERROR] Database connection failed: {error}")
        print("Run this script from your ftc-rulebot folder.")
        sys.exit(1)

    rule_count = collection.count()
    print(f"Database connection:     {time.perf_counter() - start:.3f} s")
    print(f"Rules in database:       {rule_count}")

    if rule_count == 0:
        print("[ERROR] Database is empty.")
        sys.exit(1)

    # 3. Embed the question
    start = time.perf_counter()

    try:
        embedding_response = client.embed(
            model=EMBED_MODEL,
            input=QUESTION,
            keep_alive=KEEP_ALIVE,
        )
        query_embedding = embedding_response["embeddings"][0]
    except Exception as error:
        print(f"[ERROR] Embedding failed: {error}")
        sys.exit(1)

    print(f"Question embedding:      {time.perf_counter() - start:.3f} s")

    # 4. Retrieve only the closest rule
    start = time.perf_counter()

    try:
        results = collection.query(
            query_embeddings=[query_embedding],
            n_results=min(NUM_RESULTS, rule_count),
            include=["documents", "metadatas", "distances"],
        )
    except Exception as error:
        print(f"[ERROR] Retrieval failed: {error}")
        sys.exit(1)

    print(f"Rule retrieval:          {time.perf_counter() - start:.3f} s")

    documents = results.get("documents", [[]])[0] or []
    metadatas = results.get("metadatas", [[]])[0] or []
    distances = results.get("distances", [[]])[0] or []

    if not documents:
        print("[ERROR] No rule retrieved.")
        sys.exit(1)

    # Keep only a short excerpt for this speed experiment.
    context_parts = []

    print("\nRetrieved rule:")

    for index, document in enumerate(documents):
        metadata = (
            metadatas[index]
            if index < len(metadatas) and metadatas[index]
            else {}
        )

        rule_id = (
            metadata.get("rule_id")
            or metadata.get("rule_number")
            or metadata.get("id")
            or f"Result {index + 1}"
        )

        excerpt = str(document)[:MAX_RULE_CHARS]

        print(f"ID: {rule_id}")

        if index < len(distances):
            print(f"Distance: {distances[index]:.4f}")

        print(f"Excerpt: {excerpt}")
        context_parts.append(f"{rule_id}: {excerpt}")

    # 5. Use a minimal prompt
    context = "\n".join(context_parts)

    prompt = (
        f"Use this FTC rule text to answer briefly:\n"
        f"{context}\n"
        f"Question: {QUESTION}\n"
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

            final_chunk = chunk

        generation_end = time.perf_counter()

    except Exception as error:
        print(f"\n[ERROR] Generation failed: {error}")
        sys.exit(1)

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
