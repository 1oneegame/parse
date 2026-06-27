from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher


@dataclass(slots=True)
class CatalogCandidate:
    catalog_id: str
    name: str
    category: str
    synonyms: list[str]


@dataclass(slots=True)
class NormalizationMatch:
    catalog_id: str
    normalized_name: str
    category: str
    score: float
    matched_on: str


def canonicalize_service_name(value: str) -> str:
    text = value.strip().lower().replace("ё", "е")
    text = re.sub(r"[\(\)\[\]\{\},.;:/\\\-]+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


class ServiceNormalizer:
    def __init__(self, catalog: list[CatalogCandidate]) -> None:
        self._catalog = catalog
        self._exact_index: dict[str, tuple[CatalogCandidate, str]] = {}
        for candidate in catalog:
            variants = [candidate.name, *candidate.synonyms]
            for variant in variants:
                key = canonicalize_service_name(variant)
                if key:
                    self._exact_index[key] = (candidate, variant)

    def match(
        self, raw_name: str, category: str | None = None
    ) -> NormalizationMatch | None:
        normalized_raw = canonicalize_service_name(raw_name)
        if not normalized_raw:
            return None

        exact_hit = self._exact_index.get(normalized_raw)
        if exact_hit is not None:
            candidate, matched_on = exact_hit
            return NormalizationMatch(
                catalog_id=candidate.catalog_id,
                normalized_name=candidate.name,
                category=candidate.category,
                score=1.0,
                matched_on=matched_on,
            )

        best: NormalizationMatch | None = None
        best_score = 0.0
        requested_category = category.strip().lower() if category else None

        for candidate in self._catalog:
            category_bonus = (
                0.03
                if requested_category
                and requested_category == candidate.category.lower()
                else 0.0
            )
            variants = [candidate.name, *candidate.synonyms]
            for variant in variants:
                score = (
                    SequenceMatcher(
                        None, normalized_raw, canonicalize_service_name(variant)
                    ).ratio()
                    + category_bonus
                )
                if score > best_score:
                    best_score = score
                    best = NormalizationMatch(
                        catalog_id=candidate.catalog_id,
                        normalized_name=candidate.name,
                        category=candidate.category,
                        score=min(score, 1.0),
                        matched_on=variant,
                    )

        if best is None:
            return None
        return best if best.score >= 0.84 else None
