
import sys

# Keep unusual PDF characters from crashing Windows console output.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="backslashreplace")
"""Search the competition manual with BM25+ using a typed query."""
from pathlib import Path
import pickle
import re
from time import perf_counter

# Search configuration.
PDF_PATH = Path(__file__).resolve().with_name("BIOBUZZ_Competition_Manual_TU01.pdf")
TOP_K = 3
PREVIEW_CHARS = 1000
REBUILD_INDEX = False
import time
import re
import threading
from pathlib import Path

import chromadb
import ollama

def run_bm25_search(query):
    """Prompt for a query, build or load the index, and print matching pages."""
    def tokenize(text):
        """Use case-insensitive tokens for pages and queries, retaining IDs."""
        return re.findall(r"[a-z0-9]+", text.lower())

    def excerpt(text, query_tokens, limit):
        text = " ".join(text.split())
        match = next(
            (m for m in re.finditer(r"[a-z0-9]+", text.lower())
             if m.group() in query_tokens),
            None,
        )
        start = max(0, match.start() - 150) if match else 0
        end = start + limit
        return ("..." if start else "") + text[start:end] + ("..." if end < len(text) else "")



    try:
        from pypdf import PdfReader
        from rank_bm25 import BM25Plus
    except ImportError:
        raise SystemExit("Install dependencies with: python -m pip install pypdf rank-bm25")

    if not PDF_PATH.is_file():
        raise SystemExit(f"PDF not found: {PDF_PATH}")

    # Cache is only valid for the exact PDF it was built from.
    cache_path = PDF_PATH.with_suffix(".bm25.pkl")
    stat = PDF_PATH.stat()
    pdf_key = (stat.st_size, stat.st_mtime_ns)

    started = perf_counter()
    cached = None
    if cache_path.is_file() and not REBUILD_INDEX:
        try:
            with cache_path.open("rb") as f:
                cached = pickle.load(f)
        except Exception:
            cached = None  # corrupt or from an incompatible version: rebuild
    if cached and cached["key"] == pdf_key:
        pages, index = cached["pages"], cached["index"]
        print(f"Loaded cached index ({len(pages)} pages) in {perf_counter() - started:.4f}s")
    else:
        reader = PdfReader(PDF_PATH)
        pages = []
        corpus = []
        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            tokens = tokenize(text)
            if tokens:
                pages.append((page_number, text))
                corpus.append(tokens)

        if not corpus:
            raise SystemExit("No searchable text found. Scanned PDFs need OCR first.")

        index = BM25Plus(corpus, k1=1.5, b=0.75, delta=1.0)
        print(f"Indexed {len(pages)}/{len(reader.pages)} PDF pages in {perf_counter() - started:.2f}s")
        with cache_path.open("wb") as f:
            pickle.dump({"key": pdf_key, "pages": pages, "index": index}, f)

    started = perf_counter()
    query_tokens = set(tokenize(query))
    scores = index.get_scores(sorted(query_tokens))
    candidates = [i for i, frequencies in enumerate(index.doc_freqs)
                  if query_tokens.intersection(frequencies)]
    ranked = sorted(candidates, key=lambda i: (-scores[i], pages[i][0]))[:TOP_K]
    elapsed = perf_counter() - started
    print(f"\nQuery: {query} ({elapsed:.4f}s)")
    if not ranked:
        print("No matching terms found.")
    for rank, i in enumerate(ranked, start=1):
        page_number, text = pages[i]
        print(f"\n{rank}. PDF page {page_number} | BM25+ score: {scores[i]:.4f}")
        print(excerpt(text, query_tokens, PREVIEW_CHARS))

def print_retrieved_rules(
    documents,
    metadatas,
    distances,
    scoring_strategy,
    scoring_rule_ids,
    query_type,
    scoring_reference_query,
    max_rule_chars,
):
    """Print retrieved rule details and return the context entries."""
    context_parts = []
    print("\nRetrieved rule:")

    for index, document in enumerate(documents):
        metadata = (
            metadatas[index]
            if index < len(metadatas) and metadatas[index]
            else {}
        )

        rule_id = (
            metadata.get("rule")
            or metadata.get("rule_id")
            or metadata.get("rule_number")
            or metadata.get("id")
            or f"Result {index + 1}"
        )

        if scoring_strategy and rule_id not in scoring_rule_ids:
            continue

        excerpt_limit = (
            5000
            if query_type == "motor_types"
            else 850
            if scoring_reference_query and query_type != "fouls"
            else max_rule_chars
        )
        excerpt = str(document)[:excerpt_limit]

        print(f"ID: {rule_id}")

        if index < len(distances):
            print(f"Distance: {distances[index]:.4f}")

        print(f"Excerpt: {excerpt}")
        context_parts.append(f"{rule_id}: {excerpt}")

    return context_parts


def run_bot(query):
    # ============================================================
    # SPEED TEST CONFIGURATION
    # ============================================================

    MODEL = "qwen2.5:3b"
    EMBED_MODEL = "nomic-embed-text:latest"

    DB_PATH = str(Path(__file__).resolve().with_name("biobuzz_db"))
    COLLECTION_NAME = "biobuzz_rules"

    NUM_RESULTS = 5
    MAX_RULE_CHARS = 1400
    KEEP_ALIVE = "30m"

    NUM_CTX = 4096
    # Allow complete answers and lists; relevance is controlled by the prompt.
    NUM_PREDICT = 600

    # Scoring table from the BIOBUZZ Competition Manual, Section 10.5.5.
    # The rule extractor indexes numbered rules but drops this unnumbered table.
    SCORING_GUIDE = """BIOBUZZ scoring reference. Cite the section or rule. MATCH points and RANKING POINTS (RP) are separate.

    Table 10-2 — MATCH points
    Action                                      AUTO   TELEOP
    LEAVE (robot no longer touches perimeter)     3       —
    PARK (robot partly in LOADING ZONE)            5       5
    HIVE TIP                                       20      20
    POLLEN/NECTAR left in upward CELL               —       2 each
    POLLEN/NECTAR in an owned FLOWER                —       2 each
    Bottom-most scoring NECTAR bonus                —       5
    POLLEN/NECTAR partly in GARDEN                  —       1 each
    Dash means no points in that phase.

    Table 10-2 — RANKING POINTS (RP)
    WIN: 3 RP. TIE: 1 RP.
    SWARM: 1 RP for meeting the combined LEAVE + PARK point threshold.
    POLLINATOR 1: 1 RP for meeting its HIVE TIP threshold.
    POLLINATOR 2: 1 RP for meeting its HIVE TIP threshold.
    Typical thresholds: SWARM 16 points; POLLINATOR 1 at 4 TIPS; POLLINATOR 2 at 7 TIPS. Regional/FIRST Championship thresholds are TBA; Premier Events may differ. RP do not add to MATCH points.

    Scoring details: FLOWER points require an element to be at least partly in the scoring volume between the top and middle rings. The top-most scoring NECTAR of a color sets FLOWER ownership; the bottom-most scoring NECTAR of that color earns the separate 5-point bonus. GARDEN points go to the alliance matching the element color; GARDENS are not protected.

    Timing/rules: G410 bars NECTAR entering a FLOWER scoring volume before 1:00 remains (MAJOR FOUL per NECTAR). Separately, Section 10.5.2 says FLOWER scoring cannot begin before then; earlier achievements count but are subject to penalties. Never advise early FLOWER scoring, including POLLEN. G410 does not govern CELL launches or HIVE TIP timing. G417: induce a HIVE TIP by launching POLLEN or NECTAR into an upward-facing CELL. Section 10.1: each TIP allows one of five initially staged NECTARs; at 1:00 remaining, all remaining NECTAR may enter. G418: enter FLOWERS at the top; only POLLEN may exit at the bottom. Strategy is inference, not a rule."""

    SCORING_RULE_IDS = {"G410", "G417", "G418"}
    FOUL_QUERY_TERMS = "FTC BIOBUZZ rule violations fouls penalties minor foul major foul yellow card red card"
    DIRECT_RULES = {
        "motor_limit": "R503",
        "motor_port_limit": "R505",
        "motor_types": "R501",
        "servo_limit": "R503",
        "servo_port_limit": "R505",
    }
    SCORING_QUERY_TERMS = (
        "FTC BIOBUZZ match point scoring HIVE TIP FLOWER GARDEN LEAVE PARK "
        "POLLEN NECTAR scoring criteria point values"
    )


    def classify_query(query):
        """Classify explicit rule intents before broad scoring or legality intents."""
        text = query.lower()
        # Specific rule requests take priority over general advice and legality.
        if any(term in text for term in (
            "ranking point", "ranking points", "pollinator rp", "swarm rp",
        )) or re.search(r"\brp\b", text):
            return "ranking_points"
        if any(term in text for term in (
            "foul", "fouls", "penalty", "penalties", "yellow card", "red card",
            "violation", "violations",
        )):
            return "fouls"

        asks_count = bool(re.search(
            r"\bhow many\b|\bmaximum\b|\bmax(?:imum)?\s*(?:#|number)?\b|"
            r"\bnumber of\b|\btotal of\b|\bquantity\b|\blimit\b|\bcount\b",
            text,
        ))
        if re.search(r"\bmotor\w*\b", text):
            if any(term in text for term in ("types", "models")) or (
                "which" in text and any(term in text for term in ("legal", "allowed"))
            ):
                return "motor_types"
            if asks_count:
                return "motor_port_limit" if "port" in text else "motor_limit"
            if any(term in text for term in ("legal", "allowed")):
                return "motor_types"
        if re.search(r"\bservos?\b", text) and asks_count:
            return "servo_port_limit" if "port" in text else "servo_limit"

        asks_for_advice = any(term in text for term in (
            "strategy", "strategies", "best way", "efficient", "advice",
            "maximize", "how can i", "how can we", "how should", "how do i earn",
        ))
        mentions_points = any(term in text for term in ("score", "scoring", "point", "points"))
        if asks_for_advice and mentions_points:
            if any(term in text for term in ("autonomous", "auto period", "in auto")):
                return "autonomous_strategy"
            if "flower" in text or "nectar" in text:
                return "flower_strategy"
            return "scoring_strategy"

        if any(term in text for term in (
            "legal", "allowed", "rule", "can we", "can i", "may the robot",
            "can the robot", "is it okay",
        )):
            return "legality"
        return "general"


    def answer_checked_flower_strategy(query):
        """Give a checked FLOWER answer without conflating G410 with scoring scope."""
        text = query.lower()
        flower_terms = ("strategy", "scoring", "score", "points", "ownership", "bonus")
        if "flower" not in text or not any(term in text for term in flower_terms):
            return None
        return (
            "Qualifying POLLEN/NECTAR partly between a FLOWER's top and middle "
            "rings scores 2 MATCH points each. The top-most scoring NECTAR sets "
            "alliance ownership; the bottom-most earns a separate 5-point bonus. "
            "G418: enter at top; only POLLEN exits at bottom. FLOWER scoring cannot "
            "begin before 1:00 remains; earlier achievements count but are subject "
            "to penalties. G410 also bars NECTAR entry before 1:00 (MAJOR FOUL each); "
            "do not use POLLEN as an early-scoring workaround. G410 does not limit "
            "HIVE TIP timing. (§10.5.2; G410; G418.)"
        )


    def answer_checked_hive_tip(query):
        """Keep the HIVE TIP scoring method separate from G410's FLOWER timing."""
        text = query.lower()
        if "flower" in text and any(
            term in text for term in ("strategy", "scoring", "score", "ways", "how to")
        ):
            return None
        if (
            "hive" not in text
            or not any(term in text for term in ("tip", "tipping"))
            or any(term in text for term in ("catch", "ranking", "pollinator", "threshold", " rp"))
        ):
            return None
        return (
            "A HIVE TIP scores 20 MATCH points in AUTO or TELEOP. Induce one by "
            "launching POLLEN or NECTAR into an upward-facing CELL; there is no "
            "final-minute limit. G410 limits NECTAR entry into FLOWERS only. "
            "(§10.5.1; G417; G410.)"
        )


    def main():
        checked_flower_answer = answer_checked_flower_strategy(query)
        if checked_flower_answer:
            print(f"query: {query}")
            print(f"Answer: {checked_flower_answer}")
            return

        checked_hive_answer = answer_checked_hive_tip(query)
        if checked_hive_answer:
            print(f"query: {query}")
            print(f"Answer: {checked_hive_answer}")
            return

        total_start = time.perf_counter()

        print(f"Model: {MODEL}")
        print(f"query: {query}")
        print(f"Rule retrieval cap: {NUM_RESULTS} (2 for scoring querys)")
        print(f"Maximum rule characters: {MAX_RULE_CHARS} (850 for scoring querys)")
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

        # 3. Embed the query. Add the season's scoring vocabulary for strategy
        # requests so retrieval favors scoring mechanics over removal penalties.
        start = time.perf_counter()

        query_type = classify_query(query)
        scoring_strategy = query_type in {
            "scoring_strategy", "autonomous_strategy", "flower_strategy"
        }
        scoring_reference_query = any(term in query.lower() for term in (
            "score", "scoring", "point", "points", "hive", "tip", "flower",
            "garden", "pollen", "nectar", "cell", "leave", "park", "ranking",
            "rp",
        ))
        retrieval_query = query
        if scoring_strategy:
            retrieval_query += " " + SCORING_QUERY_TERMS
        elif query_type == "ranking_points":
            retrieval_query += " FTC BIOBUZZ ranking points RP SWARM POLLINATOR win tie thresholds"
        elif query_type == "fouls":
            retrieval_query += " " + FOUL_QUERY_TERMS
        elif query_type == "legality":
            retrieval_query += " FTC BIOBUZZ rules legal allowed violation requirements"

        if scoring_reference_query and not scoring_strategy and query_type not in {"ranking_points", "fouls"}:
            retrieval_query += " " + SCORING_QUERY_TERMS

        # Questions with an exact rule mapping use only that rule, avoiding
        # unrelated semantic matches (for example, motor model lists for a count).
        direct_rule_id = DIRECT_RULES.get(query_type)
        requested_rule = re.search(r"\b([A-Z]\d{3})\b", query.upper())
        if requested_rule:
            direct_rule_id = requested_rule.group(1)
        start = time.perf_counter()
        if direct_rule_id:
            try:
                exact = collection.get(
                    where={"rule": direct_rule_id},
                    include=["documents", "metadatas"],
                )
                results = {
                    "documents": [exact.get("documents") or []],
                    "metadatas": [exact.get("metadatas") or []],
                    "distances": [[0.0] * len(exact.get("documents") or [])],
                }
            except Exception as error:
                print(f"[ERROR] Exact rule retrieval failed: {error}")
                sys.exit(1)
            print(f"Exact rule retrieval ({direct_rule_id}): {time.perf_counter() - start:.3f} s")
        else:
            try:
                embedding_response = client.embed(
                    model=EMBED_MODEL,
                    input=retrieval_query,
                    keep_alive=KEEP_ALIVE,
                )
                query_embedding = embedding_response["embeddings"][0]
            except Exception as error:
                print(f"[ERROR] Embedding failed: {error}")
                sys.exit(1)

            print(f"query embedding:      {time.perf_counter() - start:.3f} s")

            # 4. Retrieve several relevant rules when no exact rule is known.
            start = time.perf_counter()
            try:
                results = collection.query(
                    query_embeddings=[query_embedding],
                    n_results=min(
                        2 if scoring_reference_query and query_type != "fouls" else NUM_RESULTS,
                        rule_count,
                    ),
                    include=["documents", "metadatas", "distances"],
                )
            except Exception as error:
                print(f"[ERROR] Retrieval failed: {error}")
                sys.exit(1)

            print(f"Rule retrieval:          {time.perf_counter() - start:.3f} s")

        documents = results.get("documents", [[]])[0] or []
        metadatas = results.get("metadatas", [[]])[0] or []
        distances = results.get("distances", [[]])[0] or []

        # Do not rely on semantic similarity alone for these easily conflated
        # rules. Include the exact source rules from the indexed manual whenever
        # the query concerns scoring.
        if scoring_reference_query:
            present = {
                (metadata or {}).get("rule") or (metadata or {}).get("rule_id")
                for metadata in metadatas
            }
            for required_rule in ("G410", "G417", "G418"):
                if required_rule in present:
                    continue
                exact = collection.get(
                    where={"rule": required_rule},
                    include=["documents", "metadatas"],
                )
                if exact.get("documents"):
                    documents.append(exact["documents"][0])
                    metadatas.append(exact["metadatas"][0])
                    distances.append(0.0)

        if not documents:
            print("[ERROR] No rule retrieved.")
            sys.exit(1)

        # For strategy queries, print point-scoring rules and build context.
        context_parts = print_retrieved_rules(
            documents,
            metadatas,
            distances,
            scoring_strategy,
            SCORING_RULE_IDS,
            query_type,
            scoring_reference_query,
            MAX_RULE_CHARS,
        )

        # 5. Use a minimal prompt
        context = "\n".join(context_parts)

        if scoring_strategy:
            context = f"{SCORING_GUIDE}\n\nRelevant numbered rules:\n{context}"
            if query_type == "autonomous_strategy":
                strategy_focus = (
                    "Focus on the 30-second AUTO period; prioritize AUTO points. "
                    "Do not recommend FLOWER scoring in AUTO."
                )
            elif query_type == "flower_strategy":
                strategy_focus = (
                    "Focus only on FLOWERS. Preserve the separate G410 NECTAR-entry "
                    "ban and §10.5.2 scoring start time; never recommend early scoring. "
                    "Include points, ownership/bonus, and G418 paths only as relevant. "
                    "Mention HIVE TIPs only to clarify G410 does not apply."
                )
            else:
                strategy_focus = "Give practical ways to earn MATCH points."
            prompt = (
                "FTC BIOBUZZ strategy assistant. " + strategy_focus + " "
                "Use supplied point values; separate manual facts from strategy. "
                "Do not discuss penalties unless asked.\n"
                f"FTC rule context:\n{context}\n\n"
                f"query: {query}\nAnswer:"
            )
        elif query_type in DIRECT_RULES:
            if query_type == "motor_limit":
                focus = "State the total motor cap from R503. Do not list motor types or models."
            elif query_type == "motor_port_limit":
                focus = "State the motor limit per port from R505. Do not list motor types or models."
            elif query_type == "motor_types":
                focus = "List every allowed motor type in R501; do not omit entries or add unrelated actuator details."
            elif query_type == "servo_port_limit":
                focus = "State the servo limit per port from R505. Omit unrelated device types."
            else:
                focus = "State the total servo cap from R503. Omit unrelated device types."
            prompt = (
                f"Answer only the requested limit or list. {focus} Cite the rule.\n"
                f"Rule: {context}\nquery: {query}\nAnswer:"
            )
        elif query_type == "ranking_points":
            context = f"{SCORING_GUIDE}\n\nRetrieved rule context:\n{context}"
            prompt = (
                "Answer about RP only; distinguish them from MATCH points. State "
                "relevant thresholds and note event exceptions. Cite supplied sources.\n"
                f"FTC context:\n{context}\n\nquery: {query}\nAnswer:"
            )
        elif query_type == "fouls":
            if scoring_reference_query:
                context = f"{SCORING_GUIDE}\n\nRetrieved rule context:\n{context}"
            prompt = (
                "For the foul/penalty asked about, state trigger and penalty; no "
                "scoring strategy. Cite the rule ID.\n"
                f"FTC rules:\n{context}\n\nquery: {query}\nAnswer:"
            )
        else:
            if scoring_reference_query:
                context = f"{SCORING_GUIDE}\n\nRetrieved rule context:\n{context}"
            prompt = (
                "Answer directly in 1–3 concise sentences or bullets. Include only "
                "relevant facts and necessary conditions; keep timing, MATCH points, "
                "and RP distinct. If unsupported by context, say so. Cite sources.\n"
                f"{context}\n"
                f"query: {query}\n"
                "Answer:"
            )

        response_style = (
            "\nResponse: answer fully, using only information relevant to the question. "
            "Avoid introductions, repetition, and unrelated examples. Include every "
            "requested item, preserve important conditions, and cite sources."
        )
        prompt = prompt.replace(f"query: {query}\nAnswer:", f"query: {query}\n{response_style}\nAnswer:")

        print("\n" + "-" * 60)
        print(f"Prompt characters:       {len(prompt)}")
        print(f"Prompt words:            {len(prompt.split())}")
        print("-" * 60)

        # 6. Generate the answer and measure timings
        generation_start = time.perf_counter()
        first_content_time = None
        final_chunk = None
        loading_done = threading.Event()

        def show_loading_screen():
            width = 50
            inner_width = 78
            frames = "|/-\\"
            frame_index = 0
            border = "+" + "=" * inner_width + "+"
            messages = [
                "Consulting the rulebook hive...",
                "Waking up the brain bees...",
                "Tiny robot is putting on its safety goggles...",
                "Asking the bee council for a ruling...",
            ]
            panel = [
                border,
                "|" + " " * inner_width + "|",
                "|" + "BZZZT!  THE RULE BOT IS THINKING".center(inner_width) + "|",
                "|" + "Please remain calm. The bees are very qualified.".center(inner_width) + "|",
                "|" + " " * inner_width + "|",
                border,
            ]
            print("\n" + "\n".join(panel), flush=True)
            while not loading_done.is_set():
                position = frame_index % (width * 2)
                if position >= width:
                    position = width * 2 - position - 1
                bar = ["-"] * width
                bar[position] = "O"
                print(
                    f"\r{frames[frame_index % len(frames)]}  {''.join(bar)}  "
                    f"{messages[(frame_index // 8) % len(messages)]}",
                    end="",
                    flush=True,
                )
                frame_index += 1
                loading_done.wait(0.5)

        loading_thread = threading.Thread(target=show_loading_screen, daemon=True)
        loading_thread.start()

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
                    loading_done.set()
                    loading_thread.join()
                    print("\033[6A\033[JAnswer:\n", end="", flush=True)

                if content:
                    print(content, end="", flush=True)

                final_chunk = chunk

            generation_end = time.perf_counter()

        except Exception as error:
            loading_done.set()
            loading_thread.join()
            print("\033[6A\033[J", end="", flush=True)
            print(f"\n[ERROR] Generation failed: {error}")
            sys.exit(1)

        loading_done.set()
        loading_thread.join()
        if first_content_time is None:
            print("\033[6A\033[J", end="", flush=True)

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


    main()



if __name__ == "__main__":
    query = input("Enter your query: ")
    run_bot(query)
