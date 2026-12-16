"""Search the competition manual with BM25+.

Install: python -m pip install pypdf rank-bm25 chromadb ollama
Run:     python test_bm25.py
         python test_bm25.py "How many servos can a robot have?" --top-k 3
         python test_bm25.py G101 C301 --preview-chars 2500
         python asdf.py "How many servos can a robot have?" --rerank

Each PDF page is one document. The index is cached in <pdf>.bm25.pkl and
rebuilt when the PDF changes (or with --rebuild). Scores measure lexical relevance, not confidence.
"""

import argparse
from pathlib import Path
import pickle
import re
from time import perf_counter


def tokenize(text):
    """Use the same case-insensitive tokens for pages and queries, retaining IDs."""
    return re.findall(r"[a-z0-9]+", text.lower())


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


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


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("queries", nargs="*", default=["G101", "C301"])
    parser.add_argument("--pdf", type=Path, default=Path(__file__).with_name("BIOBUZZ_Competition_Manual_TU01.pdf"))
    parser.add_argument("--top-k", type=positive_int, default=3)
    parser.add_argument("--preview-chars", type=positive_int, default=1000)
    parser.add_argument("--rebuild", action="store_true", help="ignore the cached index")
    args = parser.parse_args()

    try:
        from pypdf import PdfReader
        from rank_bm25 import BM25Plus
    except ImportError:
        parser.exit(1, "Install dependencies: python -m pip install pypdf rank-bm25\n")

    if not args.pdf.is_file():
        parser.error(f"PDF not found: {args.pdf}")

    # Cache is only valid for the exact PDF it was built from.
    cache_path = args.pdf.with_suffix(".bm25.pkl")
    stat = args.pdf.stat()
    pdf_key = (stat.st_size, stat.st_mtime_ns)

    started = perf_counter()
    cached = None
    if cache_path.is_file() and not args.rebuild:
        try:
            with cache_path.open("rb") as f:
                cached = pickle.load(f)
        except Exception:
            cached = None  # corrupt or from an incompatible version: rebuild
    if cached and cached["key"] == pdf_key:
        pages, index = cached["pages"], cached["index"]
        print(f"Loaded cached index ({len(pages)} pages) in {perf_counter() - started:.4f}s")
    else:
        reader = PdfReader(args.pdf)
        pages = []
        corpus = []
        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            tokens = tokenize(text)
            if tokens:
                pages.append((page_number, text))
                corpus.append(tokens)

        if not corpus:
            parser.exit(1, "No searchable text found. Scanned PDFs need OCR first.\n")

        index = BM25Plus(corpus, k1=1.5, b=0.75, delta=1.0)
        print(f"Indexed {len(pages)}/{len(reader.pages)} PDF pages in {perf_counter() - started:.2f}s")
        with cache_path.open("wb") as f:
            pickle.dump({"key": pdf_key, "pages": pages, "index": index}, f)

    for query in args.queries:
        started = perf_counter()
        query_tokens = set(tokenize(query))
        scores = index.get_scores(sorted(query_tokens))
        candidates = [i for i, frequencies in enumerate(index.doc_freqs)
                      if query_tokens.intersection(frequencies)]
        ranked = sorted(candidates, key=lambda i: (-scores[i], pages[i][0]))[:args.top_k]
        elapsed = perf_counter() - started
        print(f"\nQuery: {query} ({elapsed:.4f}s)")
        if not ranked:
            print("No matching terms found.")
        for rank, i in enumerate(ranked, start=1):
            page_number, text = pages[i]
            print(f"\n{rank}. PDF page {page_number} | BM25+ score: {scores[i]:.4f}")
            print(excerpt(text, query_tokens, args.preview_chars))


if __name__ == "__main__":
    main()
