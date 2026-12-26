"""Measures how often the semantic cache is right, for several similarity thresholds.

    uv run python scripts/calibrate_cache.py

It reads pairs of questions from `tests/data`. For the pairs marked `same`, the answer to the first
question also answers the second, so the cache should hit. For those marked `different` it must not.
The rules in `meaning.py` were written with the first file open. The second file was written
afterwards and scored without changing the rules, so its numbers are the honest ones.
"""

from pathlib import Path

from tomato.gateway.cache.embedder import Embedder
from tomato.gateway.cache.meaning import same_question
from tomato.shared.settings import get_settings

DATA = Path(__file__).parent.parent / "tests" / "data"
FILES = {
    "Pairs used to write the rules": "cache_pairs.tsv",
    "Pairs held back": "cache_pairs_held_back.tsv",
}
THRESHOLDS = [0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95]

# Whether the pair should hit, how similar it is, and whether the rules see the same question.
Score = tuple[bool, float, bool]


def read_scores(path: Path, embedder: Embedder) -> list[Score]:
    """Score every pair in a file."""
    scores = []
    for line in path.read_text().splitlines():
        label, first, second = line.split("\t")
        similarity = float(embedder.embed(first) @ embedder.embed(second))
        scores.append((label == "same", similarity, same_question(first, second)))
    return scores


def show(title: str, scores: list[Score]) -> None:
    """Print one row for each threshold."""
    same = [score for score in scores if score[0]]
    different = [score for score in scores if not score[0]]
    print(f"\n{title}: {len(same)} same, {len(different)} different\n")
    print("| Threshold | Hits, similarity only | Wrong | Hits, with the meaning check | Wrong |")
    print("|---|---|---|---|---|")
    for threshold in THRESHOLDS:
        cells = []
        for checked in (False, True):
            for group in (same, different):
                hits = sum(s >= threshold and (rules or not checked) for _, s, rules in group)
                cells.append(f"{hits} ({hits / len(group):.0%})")
        print(f"| {threshold:.2f} | {' | '.join(cells)} |")


def main() -> None:
    """Score both files."""
    embedder = Embedder(get_settings().embedding_model_dir)
    for title, name in FILES.items():
        show(title, read_scores(DATA / name, embedder))


if __name__ == "__main__":
    main()
