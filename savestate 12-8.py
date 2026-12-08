from pathlib import Path
import pickle
import re
from time import perf_counter

# Search configuration.
PDF_PATH = Path(__file__).resolve().with_name("BIOBUZZ_Competition_Manual_TU01.pdf")
TOP_K = 3
PREVIEW_CHARS = 1000
REBUILD_INDEX = False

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