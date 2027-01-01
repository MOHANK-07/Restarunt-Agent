"""Hybrid retrieval and the adaptive retrieval pipeline over the knowledge base.

``KnowledgeRetriever.retrieve`` runs, for one question:

1. Query analysis and the retrieval decision (``app.rag.analysis``). Greetings and
   live-data-only questions stop here: nothing is searched.
2. A rewrite with canonical words, only when the question uses other words.
3. Hard metadata filters (menu section, vegetarian mark) when no dish is named, and
   the generated allergen lists only for the allergens an allergen question names.
4. BM25 keyword search (Okapi BM25, k1 1.2, b 0.75; headings count twice).
5. Semantic search: one query embedding (cached), cosine similarity in NumPy.
6. Reciprocal Rank Fusion of both rankings (k = 60).
7. Reranking of the fused top 12 with deterministic features: fused rank, the
   share of query terms a chunk covers (canonical synonyms count), heading match,
   named dish, topic and, for allergy questions, safety chunks. It is a weighted
   sum of hand-set features, not a learned model and not a cross-encoder.
8. A relevance gate. A named dish's own section is primary evidence (unless the
   question asks why live data is what it is); otherwise the best candidate is, if
   it covers at least half of the query terms (weighted by IDF, so rare words count
   most and words no chunk uses count against it) or stands out semantically
   (cosine at least 3 standard deviations above the mean over all chunks;
   heuristic, to be calibrated by the offline evaluation). Further sections join
   only if they repeat the primary's direct support or add key terms it lacks (see
   ``_assess``). Allergy questions always get the allergen-safety chunks. A broad
   question about the policies as a whole (``QueryAnalysis.overview``) gets the policy
   overview section alone, whatever ranks first; every other question never sees it.
   A complaint about the food served (``QueryAnalysis.complaint``) is searched as a
   food quality question, with a named dish as context only.
9. At most one corrective cycle (``BARATIE_MAX_CORRECTIVE_RETRIEVAL_RETRIES``) when
   evidence is insufficient: words corrected to the nearest knowledge-base word
   (one edit for 5 to 7 letters, two from 8) and hard filters relaxed. It runs only
   if one of these changes something, and is assessed again; if evidence is still
   insufficient the result says so and nothing is made up.

Semantic search degrades to keyword search, recorded with the reason, when the
index is missing, stale or incompatible, live calls are off, no key is set, the
endpoint is cooling down or fails, or the workflow's embedding budget or the
daily call cap is used up.

``search`` runs one plain method (keyword, semantic or hybrid with RRF) without
analysis, filters, reranking or correction, for the offline baselines.
"""

import math
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

import numpy as np

from app.llm.budget import WorkflowBudget
from app.llm.errors import BudgetExceeded
from app.rag.analysis import MetadataFilter, QueryAnalysis, QueryAnalyzer
from app.rag.corpus import Chunk, Corpus
from app.rag.index import EmbeddingIndex
from app.rag.menu_knowledge import ALLERGEN_MENTIONS_DOC_ID, MENU_DOC_ID
from app.rag.semantic import QueryEmbedder
from app.rag.text import clean_text, scrub_private, terms

Timer = Callable[[], float]

RRF_K = 60
CANDIDATES_PER_LIST = 20
RERANK_POOL = 12
MAX_EVIDENCE = 4
RERANKER = "deterministic-features-v1"
RERANK_WEIGHTS = {
    "fused": 0.35,
    "coverage": 0.30,
    "heading": 0.10,
    "dish": 0.10,
    "topic": 0.10,
    "safety": 0.05,
}
LEXICAL_MIN_COVERAGE = 0.5
EVIDENCE_MIN_COVERAGE = 0.5
SEMANTIC_MIN_Z = 3.0
EVIDENCE_MIN_Z = 2.0
EVIDENCE_MIN_SHARE = 0.6  # of the best candidate's rerank score
COMPLEMENT_MIN_SHARE = 0.25  # of the question's IDF weight, for a section that adds terms
SAFETY_CHUNK_IDS = ("allergens#not-verified", "allergens#what-to-do")
# Answers a broad question about the policies as a whole (``QueryAnalysis.overview``).
POLICY_OVERVIEW_ID = "restaurant_policies#overview"

Grade = Literal["sufficient", "insufficient", "not_needed"]
Method = Literal["hybrid", "keyword", "semantic", "none"]
StepStatus = Literal["completed", "skipped", "fallback", "failed"]


class RetrievalMode(StrEnum):
    KEYWORD = "keyword"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


@dataclass(frozen=True, slots=True)
class TraceStep:
    """One executed (or skipped) pipeline step. ``detail`` is fixed text and counts only."""

    name: str
    status: StepStatus
    duration_ms: int
    detail: str = ""
    cycle: int = 1

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status,
            "durationMs": self.duration_ms,
            "detail": self.detail,
            "cycle": self.cycle,
        }


EvidenceRole = Literal["primary", "supporting", "safety"]


@dataclass(frozen=True, slots=True)
class Evidence:
    chunk: Chunk
    rank: int
    score: float  # rerank score, 0 to 1
    coverage: float
    bm25_rank: int | None
    semantic_rank: int | None
    semantic_score: float | None
    forced: bool = False  # added because the question is about allergies
    # primary: the named dish or the best section; supporting: adds or repeats its
    # support; safety: the allergen notice sections an allergy question always gets.
    role: EvidenceRole = "primary"
    direct_terms: frozenset[str] = frozenset()  # key terms the section itself contains

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.chunk.id,
            "label": self.chunk.label,
            "rank": self.rank,
            "role": self.role,
            "score": round(self.score, 4),
            "bm25Rank": self.bm25_rank,
            "semanticRank": self.semantic_rank,
            "forced": self.forced,
        }


@dataclass(frozen=True)
class RetrievalResult:
    analysis: QueryAnalysis
    method: Method
    semantic: str  # "used", "cache", "not_needed" or why it was not used
    grade: Grade
    evidence: tuple[Evidence, ...]
    corrected: bool
    cycles: int
    trace: tuple[TraceStep, ...]
    duration_ms: int
    grade_reason: str = ""
    refinements: tuple[str, ...] = ()
    reranker: str = RERANKER

    @property
    def decision(self) -> str:
        return self.analysis.decision

    @property
    def sufficient(self) -> bool:
        return self.grade == "sufficient"

    def summary(self) -> dict[str, object]:
        """JSON-safe and sanitized (no question text), for traces and visualization."""
        return {
            "decision": self.analysis.decision,
            "method": self.method,
            "semantic": self.semantic,
            "reranker": self.reranker if self.method != "none" else None,
            "grade": self.grade,
            "gradeReason": self.grade_reason,
            "corrected": self.corrected,
            "cycles": self.cycles,
            "refinements": list(self.refinements),
            "rewritten": self.analysis.rewritten,
            "filters": self.analysis.filters.describe(),
            "safety": self.analysis.safety,
            "toolNeeds": list(self.analysis.tool_needs),
            "evidence": [item.as_dict() for item in self.evidence],
            "durationMs": self.duration_ms,
            "steps": [step.as_dict() for step in self.trace],
        }


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk: Chunk
    rank: int
    score: float


@dataclass(frozen=True, slots=True)
class SearchResult:
    mode: RetrievalMode
    hits: tuple[SearchHit, ...]
    semantic: str  # "used", "cache", "not_used" or why it was unavailable
    duration_ms: int


class BM25Index:
    """Okapi BM25 over each chunk's document title and section (counted twice) and text."""

    def __init__(self, corpus: Corpus, *, k1: float = 1.2, b: float = 0.75) -> None:
        self.corpus = corpus
        self.k1, self.b = k1, b
        headings = [terms(f"{chunk.doc_title} {chunk.section}") for chunk in corpus.chunks]
        documents = [
            Counter(heading * 2 + terms(chunk.text))
            for heading, chunk in zip(headings, corpus.chunks, strict=True)
        ]
        self.heading_terms = tuple(frozenset(heading) for heading in headings)
        self.section_terms = tuple(frozenset(terms(chunk.section)) for chunk in corpus.chunks)
        self.chunk_terms = tuple(frozenset(document) for document in documents)
        self._lengths = np.array([sum(doc.values()) for doc in documents], dtype=np.float64)
        self._average = float(self._lengths.mean()) if documents else 1.0
        postings: dict[str, list[tuple[int, int]]] = {}
        for position, document in enumerate(documents):
            for term, count in document.items():
                postings.setdefault(term, []).append((position, count))
        count = len(documents)
        self.document_frequency = {term: len(items) for term, items in postings.items()}
        self._idf = {
            term: math.log(1 + (count - df + 0.5) / (df + 0.5))
            for term, df in self.document_frequency.items()
        }
        self._postings = {
            term: (
                np.array([position for position, _ in items], dtype=np.int64),
                np.array([tf for _, tf in items], dtype=np.float64),
            )
            for term, items in postings.items()
        }
        self.vocabulary = frozenset(postings)
        # A term no chunk uses weighs as much as the rarest one.
        self.max_idf = math.log(1 + (count - 1 + 0.5) / 1.5) if count else 1.0

    def idf(self, term: str) -> float:
        return self._idf.get(term, self.max_idf)

    def scores(self, query_terms: Sequence[str]) -> np.ndarray:
        scores = np.zeros(len(self.corpus.chunks), dtype=np.float64)
        for term in dict.fromkeys(query_terms):
            posting = self._postings.get(term)
            if posting is None:
                continue
            positions, tf = posting
            length = self._lengths[positions] / self._average
            norm = tf + self.k1 * (1 - self.b + self.b * length)
            scores[positions] += self._idf[term] * tf * (self.k1 + 1) / norm
        return scores

    def correct(self, term: str) -> str | None:
        """The vocabulary term one edit away (two for long words), most common first."""
        if term in self.vocabulary or not term.isalpha():
            return None
        if len(term) < 5:
            return None  # short words have too many neighbours ("park" -> "mark")
        limit = 1 if len(term) < 8 else 2
        best: tuple[int, int, str] | None = None
        for word in self.vocabulary:
            if abs(len(word) - len(term)) > limit or not word.isalpha():
                continue
            distance = _edit_distance(term, word, limit)
            if distance <= limit:
                key = (distance, -self.document_frequency[word], word)
                if best is None or key < best:
                    best = key
        return best[2] if best else None


def _edit_distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, giving up (limit + 1) once it exceeds ``limit``."""
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, start=1):
        current = [i] + [0] * len(b)
        for j, char_b in enumerate(b, start=1):
            current[j] = min(
                previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (char_a != char_b)
            )
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def _ranked(scores: np.ndarray, allowed: np.ndarray, limit: int, *, positive: bool) -> list[int]:
    """Indices by score, best first, equal scores in corpus order."""
    keep = allowed & (scores > 0) if positive else allowed
    candidates = np.flatnonzero(keep)
    order = candidates[np.lexsort((candidates, -scores[candidates]))]
    return order[:limit].tolist()


def reciprocal_rank_fusion(rankings: Sequence[Sequence[int]], k: int = RRF_K) -> dict[int, float]:
    """``sum(1 / (k + rank))`` over the rankings each item appears in (ranks start at 1)."""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            fused[item] = fused.get(item, 0.0) + 1.0 / (k + rank)
    return fused


@dataclass
class _Candidate:
    position: int
    fused: float
    bm25_rank: int | None
    semantic_rank: int | None
    semantic_score: float | None
    semantic_z: float | None
    coverage: float = 0.0
    direct: float = 0.0  # coverage without synonyms
    direct_terms: frozenset[str] = frozenset()
    covered_terms: frozenset[str] = frozenset()  # directly or through a synonym
    heading: float = 0.0  # coverage of the document title and section heading
    section: float = 0.0  # coverage of the section heading alone
    score: float = 0.0
    dish_exact: bool = False


@dataclass(frozen=True, slots=True)
class _Semantic:
    """One query embedding attempt: the text, the vector or None, and the state."""

    text: str
    vector: np.ndarray | None
    state: str


@dataclass
class _Cycle:
    candidates: list[_Candidate]
    method: Method
    semantic: _Semantic
    grade: Grade
    reason: str
    evidence: tuple[Evidence, ...]


@dataclass
class _Query:
    """What one cycle searches for."""

    bm25_terms: tuple[str, ...]
    semantic_text: str
    key_terms: tuple[str, ...]
    filters: MetadataFilter
    refinements: tuple[str, ...] = ()


@dataclass
class _Trace:
    timer: Timer
    steps: list[TraceStep] = field(default_factory=list)
    cycle: int = 1

    def add(self, name: str, status: StepStatus, started: float, detail: str = "") -> None:
        duration = max(0, round((self.timer() - started) * 1000))
        self.steps.append(TraceStep(name, status, duration, detail, self.cycle))


class KnowledgeRetriever:
    def __init__(
        self,
        corpus: Corpus,
        *,
        index: EmbeddingIndex | None = None,
        query_embedder: QueryEmbedder | None = None,
        semantic_off_reason: str | None = None,
        bm25: BM25Index | None = None,
        timer: Timer = time.perf_counter,
    ) -> None:
        if index is not None and index.corpus is not corpus:
            raise ValueError("the index belongs to another corpus")
        self.corpus = corpus
        self.analyzer = QueryAnalyzer(corpus)
        self.bm25 = bm25 or BM25Index(corpus)
        self.index = index
        self.query_embedder = query_embedder
        self._off_reason = semantic_off_reason
        self._timer = timer
        self._safety_positions = tuple(
            corpus.position[chunk_id] for chunk_id in SAFETY_CHUNK_IDS if chunk_id in corpus.by_id
        )
        # Each dish's own menu section, and the generated allergen lists by group.
        self._dish_positions = {
            chunk.food_ids[0]: position
            for position, chunk in enumerate(corpus.chunks)
            if chunk.doc_id == MENU_DOC_ID and len(chunk.food_ids) == 1
        }
        self._overview_position = corpus.position.get(POLICY_OVERVIEW_ID)
        self._allergen_lists = {
            position: chunk.id.split("#", 1)[1]
            for position, chunk in enumerate(corpus.chunks)
            if chunk.doc_id == ALLERGEN_MENTIONS_DOC_ID
        }

    @property
    def semantic_status(self) -> str:
        """``ready`` or why semantic search is not used (off, index_stale, disabled, ...)."""
        if self.index is None or self.query_embedder is None:
            return self._off_reason or "off"
        return self.query_embedder.unavailable_reason() or "ready"

    # --- Plain methods, for baselines ----------------------------------------------------

    async def search(
        self, query: str, budget: WorkflowBudget, *, mode: RetrievalMode, top_k: int = 5
    ) -> SearchResult:
        """One retrieval method on the raw question: no analysis, filters, rerank or retry."""
        started = self._timer()
        if top_k < 1:
            raise ValueError("top_k must be at least 1")
        text = scrub_private(clean_text(query)).strip()
        if not text:
            raise ValueError("the question is empty")
        allowed = np.ones(len(self.corpus.chunks), dtype=bool)
        keyword: list[int] = []
        bm25_scores = self.bm25.scores(terms(text))
        if mode is not RetrievalMode.SEMANTIC:
            keyword = _ranked(bm25_scores, allowed, CANDIDATES_PER_LIST, positive=True)
        semantic: list[int] = []
        semantic_state = "not_used"
        sem_scores: np.ndarray | None = None
        if mode is not RetrievalMode.KEYWORD:
            vector, semantic_state = await self._vector(text, budget)
            if vector is not None and self.index is not None:
                sem_scores = self.index.scores(vector)
                semantic = _ranked(sem_scores, allowed, CANDIDATES_PER_LIST, positive=False)
        if mode is RetrievalMode.KEYWORD:
            scored = [(p, float(bm25_scores[p])) for p in keyword]
        elif mode is RetrievalMode.SEMANTIC:
            scored = [(p, float(sem_scores[p])) for p in semantic] if sem_scores is not None else []
        else:
            fused = reciprocal_rank_fusion([keyword, semantic])
            scored = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
        hits = tuple(
            SearchHit(self.corpus.chunks[position], rank, score)
            for rank, (position, score) in enumerate(scored[:top_k], start=1)
        )
        return SearchResult(mode, hits, semantic_state, self._ms(started))

    # --- Adaptive pipeline -----------------------------------------------------------------

    async def retrieve(self, question: str, budget: WorkflowBudget) -> RetrievalResult:
        """The adaptive pipeline in the module docstring. Raises ``ValueError`` for an empty
        question and ``BudgetExceeded`` only when the workflow is out of time."""
        started = self._timer()
        trace = _Trace(self._timer)
        step = self._timer()
        analysis = self.analyzer.analyze(question)
        trace.add("query_analysis", "completed", step, _analysis_detail(analysis))
        if analysis.decision != "retrieve":
            trace.add("retrieval_decision", "completed", self._timer(), analysis.reason)
            return RetrievalResult(
                analysis=analysis,
                method="none",
                semantic="not_needed",
                grade="not_needed",
                evidence=(),
                corrected=False,
                cycles=0,
                trace=tuple(trace.steps),
                duration_ms=self._ms(started),
                grade_reason=analysis.reason,
            )
        budget.check_deadline()
        trace.add("retrieval_decision", "completed", self._timer(), "retrieve")
        step = self._timer()
        if analysis.rewritten:
            trace.add("query_rewrite", "completed", step, f"{len(analysis.expansions)} terms added")
        else:
            trace.add("query_rewrite", "skipped", step, "not useful")
        query = _Query(
            bm25_terms=analysis.search_terms,
            semantic_text=analysis.text,
            key_terms=analysis.key_terms,
            filters=analysis.filters,
        )
        first = await self._cycle(analysis, query, budget, trace, previous=None)
        final, corrected, refinements = first, False, ()
        if first.grade != "sufficient":
            final, corrected, refinements = await self._correct(
                analysis, query, first, budget, trace
            )
        return RetrievalResult(
            analysis=analysis,
            method=final.method,
            semantic=_state_name(final.semantic.state),
            grade=final.grade,
            evidence=final.evidence,
            corrected=corrected,
            cycles=2 if corrected else 1,
            trace=tuple(trace.steps),
            duration_ms=self._ms(started),
            grade_reason=final.reason,
            refinements=refinements,
        )

    async def _correct(
        self,
        analysis: QueryAnalysis,
        query: _Query,
        first: _Cycle,
        budget: WorkflowBudget,
        trace: _Trace,
    ) -> tuple[_Cycle, bool, tuple[str, ...]]:
        step = self._timer()
        refined = self._refine(analysis, query)
        if refined is None:
            trace.add("corrective_retrieval", "skipped", step, "nothing to refine")
            return first, False, ()
        try:
            budget.take_retrieval_retry()
        except BudgetExceeded as exc:
            if exc.limit != "retrieval_retries":
                raise
            trace.add("corrective_retrieval", "skipped", step, "retry limit reached")
            return first, False, ()
        budget.check_deadline()
        trace.add("corrective_retrieval", "completed", step, ", ".join(refined.refinements))
        trace.cycle = 2
        second = await self._cycle(analysis, refined, budget, trace, previous=first.semantic)
        return second, True, refined.refinements

    def _refine(self, analysis: QueryAnalysis, query: _Query) -> _Query | None:
        notes: list[str] = []
        corrections = {
            term: fixed
            for term in query.key_terms
            if term not in self.bm25.vocabulary and (fixed := self.bm25.correct(term))
        }
        if corrections:
            notes.append(f"spelling corrected ({len(corrections)})")
        key_terms = tuple(dict.fromkeys(corrections.get(term, term) for term in query.key_terms))
        filters = query.filters
        if filters.active:
            notes.append("filters relaxed")
            filters = MetadataFilter()
        if not notes:
            return None
        bm25_terms = tuple(dict.fromkeys(corrections.get(t, t) for t in query.bm25_terms))
        semantic_text = query.semantic_text
        if corrections:
            semantic_text = f"{semantic_text} ({' '.join(corrections.values())})"
        return _Query(bm25_terms, semantic_text, key_terms, filters, tuple(notes))

    async def _cycle(
        self,
        analysis: QueryAnalysis,
        query: _Query,
        budget: WorkflowBudget,
        trace: _Trace,
        *,
        previous: _Semantic | None,
    ) -> _Cycle:
        chunks = self.corpus.chunks
        step = self._timer()
        allowed = np.array([query.filters.allows(chunk) for chunk in chunks], dtype=bool)
        # Allergen lists only for the allergens the question names (never relaxed).
        for position, group in self._allergen_lists.items():
            if group not in analysis.allergen_groups:
                allowed[position] = False
        # The policy overview repeats the main rules in brief: it answers broad questions
        # only, so a specific question ("Are pets allowed?") gets the rule's own section.
        if self._overview_position is not None and not analysis.overview:
            allowed[self._overview_position] = False
        named = ", ".join(sorted(analysis.allergen_groups)) or "none"
        detail = f"allergen lists: {named}; {int(allowed.sum())} of {len(chunks)} chunks"
        if query.filters.active:
            detail = f"{_filter_detail(query.filters)}; {detail}"
        trace.add("metadata_filter", "completed", step, detail)

        step = self._timer()
        bm25_scores = self.bm25.scores(query.bm25_terms)
        keyword = _ranked(bm25_scores, allowed, CANDIDATES_PER_LIST, positive=True)
        trace.add("bm25", "completed", step, f"{len(keyword)} matches")

        step = self._timer()
        if previous is not None and previous.text == query.semantic_text:
            # The same text again: reuse the vector, or the reason there is none.
            attempt = _Semantic(
                previous.text,
                previous.vector,
                "reused" if previous.vector is not None else previous.state,
            )
        else:
            vector, state = await self._vector(query.semantic_text, budget)
            attempt = _Semantic(query.semantic_text, vector, state)
        semantic: list[int] = []
        sem_scores: np.ndarray | None = None
        if attempt.vector is not None and self.index is not None:
            sem_scores = self.index.scores(attempt.vector)
            semantic = _ranked(sem_scores, allowed, CANDIDATES_PER_LIST, positive=False)
            trace.add(
                "semantic", "completed", step, f"{len(semantic)} candidates ({attempt.state})"
            )
            method: Method = "hybrid"
        else:
            status: StepStatus = "skipped" if attempt.state in _OFF_STATES else "fallback"
            trace.add("semantic", status, step, f"{attempt.state}; keyword only")
            method = "keyword"

        step = self._timer()
        fused = reciprocal_rank_fusion([keyword, semantic] if semantic else [keyword])
        if semantic:
            trace.add("rrf", "completed", step, f"{len(fused)} candidates from 2 rankings")
        else:
            trace.add("rrf", "skipped", step, "one ranking")
        z_scores = _z_scores(sem_scores, allowed) if sem_scores is not None else None
        pool = sorted(fused.items(), key=lambda item: (-item[1], item[0]))[:RERANK_POOL]
        bm25_rank = {position: rank for rank, position in enumerate(keyword, start=1)}
        sem_rank = {position: rank for rank, position in enumerate(semantic, start=1)}
        candidates = [
            _Candidate(
                position=position,
                fused=score,
                bm25_rank=bm25_rank.get(position),
                semantic_rank=sem_rank.get(position),
                semantic_score=None if sem_scores is None else float(sem_scores[position]),
                semantic_z=None if z_scores is None else float(z_scores[position]),
            )
            for position, score in pool
        ]

        step = self._timer()
        self._rerank(candidates, analysis, query)
        if candidates:
            trace.add("rerank", "completed", step, f"{len(candidates)} candidates, {RERANKER}")
        else:
            trace.add("rerank", "skipped", step, "no candidates")

        step = self._timer()
        grade, reason, evidence = self._assess(candidates, analysis, query, allowed)
        trace.add("relevance", "completed", step, f"{grade}: {reason}")
        return _Cycle(candidates, method, attempt, grade, reason, evidence)

    async def _vector(self, text: str, budget: WorkflowBudget) -> tuple[np.ndarray | None, str]:
        if self.index is None or self.query_embedder is None:
            return None, self._off_reason or "off"
        result = await self.query_embedder.embed(text, budget)
        if result.vector is None:
            return None, result.reason or "unavailable"
        return result.vector, "cache" if result.source == "cache" else "used"

    def _rerank(self, candidates: list[_Candidate], analysis: QueryAnalysis, query: _Query) -> None:
        if not candidates:
            return
        best_fused = max(candidate.fused for candidate in candidates)
        dishes = set(analysis.dish_ids)
        for candidate in candidates:
            chunk = self.corpus.chunks[candidate.position]
            self._match(candidate, query.key_terms, analysis)
            candidate.dish_exact = len(chunk.food_ids) == 1 and chunk.food_ids[0] in dishes
            dish = 1.0 if candidate.dish_exact else 0.5 if dishes & set(chunk.food_ids) else 0.0
            if analysis.explains or analysis.complaint:
                dish = 0.0  # the dish is context, not what is explained
            features = {
                "fused": candidate.fused / best_fused,
                "coverage": candidate.coverage,
                "heading": candidate.heading,
                "dish": dish,
                "topic": 1.0 if chunk.topic in analysis.topics else 0.0,
                "safety": 1.0 if analysis.safety and chunk.safety else 0.0,
            }
            candidate.score = sum(RERANK_WEIGHTS[name] * value for name, value in features.items())
        candidates.sort(key=lambda candidate: (-candidate.score, candidate.position))

    def _match(
        self, candidate: _Candidate, key_terms: Sequence[str], analysis: QueryAnalysis
    ) -> None:
        coverage, direct, direct_terms, covered_terms = self._coverage(
            key_terms, self.bm25.chunk_terms[candidate.position], analysis
        )
        candidate.coverage, candidate.direct = coverage, direct
        candidate.direct_terms, candidate.covered_terms = direct_terms, covered_terms
        heading_terms = self.bm25.heading_terms[candidate.position]
        candidate.heading = self._coverage(key_terms, heading_terms, analysis)[0]
        section_terms = self.bm25.section_terms[candidate.position]
        candidate.section = self._coverage(key_terms, section_terms, analysis)[0]

    def _coverage(
        self, key_terms: Sequence[str], chunk_terms: frozenset[str], analysis: QueryAnalysis
    ) -> tuple[float, float, frozenset[str], frozenset[str]]:
        """IDF-weighted shares of the key terms a chunk contains: directly or as a synonym,
        and directly only; then the terms themselves.

        A term that no chunk uses weighs as much as the rarest term, so a question
        about something the knowledge base never mentions ("parking") scores low.
        """
        if not key_terms:
            return 0.0, 0.0, frozenset(), frozenset()
        total = covered = direct = 0.0
        direct_terms: set[str] = set()
        covered_terms: set[str] = set()
        for term in key_terms:
            weight = self.bm25.idf(term)
            total += weight
            if term in chunk_terms:
                direct += weight
                direct_terms.add(term)
            if term in chunk_terms or analysis.synonyms.get(term, frozenset()) & chunk_terms:
                covered += weight
                covered_terms.add(term)
        return covered / total, direct / total, frozenset(direct_terms), frozenset(covered_terms)

    def _share(self, found: frozenset[str], key_terms: Sequence[str]) -> float:
        total = sum(self.bm25.idf(term) for term in key_terms)
        return sum(self.bm25.idf(term) for term in found) / total if total else 0.0

    def _assess(
        self,
        candidates: list[_Candidate],
        analysis: QueryAnalysis,
        query: _Query,
        allowed: np.ndarray,
    ) -> tuple[Grade, str, tuple[Evidence, ...]]:
        """Primary evidence, then sections that add to it, then the allergy notice sections.

        - Primary: the sections of the dishes the question names (unless it asks why
          live data is what it is), otherwise the best candidate if it passes the gate.
        - Supporting: a candidate within 60 % of the best score that either repeats all
          of the primary's direct support at least as well (in its text and its own
          heading, and passing the evidence bar itself), or contains key terms that no
          chosen section covers yet (at least a quarter of the question by IDF weight).
          Synonym-only matches never add a section, so one that merely shares a broad
          word ("offer", "food") stays out.
        """
        grade: Grade = "insufficient"
        reason = "no candidates"
        primary: list[_Candidate] = []
        if analysis.dish_ids and not (analysis.explains or analysis.complaint):
            pool = {candidate.position: candidate for candidate in candidates}
            for dish_id in analysis.dish_ids:
                position = self._dish_positions.get(dish_id)
                if position is None or not allowed[position]:
                    continue
                candidate = pool.get(position)
                if candidate is None:  # always relevant, even if not ranked this time
                    candidate = _Candidate(position, 0.0, None, None, None, None, dish_exact=True)
                    self._match(candidate, query.key_terms, analysis)
                primary.append(candidate)
            if primary:
                reason = "named dish"
        position = self._overview_position
        if not primary and analysis.overview and position is not None and allowed[position]:
            # Always the overview, even if a single rule outranks it this time.
            pool = {candidate.position: candidate for candidate in candidates}
            candidate = pool.get(position)
            if candidate is None:
                candidate = _Candidate(position, 0.0, None, None, None, None)
                self._match(candidate, query.key_terms, analysis)
            primary, reason = [candidate], "policy overview"
        if not primary and candidates:
            top = candidates[0]
            if top.bm25_rank is not None and top.coverage >= LEXICAL_MIN_COVERAGE:
                reason = f"lexical coverage {top.coverage:.2f}"
                primary = [top]
            elif top.semantic_z is not None and top.semantic_z >= SEMANTIC_MIN_Z:
                reason = f"semantic z {top.semantic_z:.1f}"
                primary = [top]
            else:
                reason = f"weak (coverage {top.coverage:.2f})"
        chosen = list(primary)
        # The overview is complete on its own; a section that merely shares a word with
        # the question ("cannot rule it out") would not make it more complete.
        overview = reason == "policy overview"
        if primary:
            grade = "sufficient"
            lead = primary[0]
            semantic_lead = reason.startswith("semantic")
            covered = frozenset().union(*(candidate.covered_terms for candidate in primary))
            floor = candidates[0].score * EVIDENCE_MIN_SHARE if candidates else 0.0
            taken = {candidate.position for candidate in primary}
            for candidate in candidates:
                if overview or len(chosen) >= MAX_EVIDENCE:
                    break
                if candidate.position in taken or candidate.score < floor:
                    continue
                if semantic_lead:
                    adds = (
                        candidate.semantic_z is not None and candidate.semantic_z >= SEMANTIC_MIN_Z
                    )
                elif not _supported(candidate):
                    new = candidate.direct_terms - covered
                    adds = (
                        candidate.bm25_rank is not None
                        and self._share(new, query.key_terms) >= COMPLEMENT_MIN_SHARE
                    )
                else:
                    repeats = (
                        bool(lead.direct_terms)
                        and candidate.direct_terms >= lead.direct_terms
                        and candidate.coverage >= lead.coverage - 1e-9
                        and candidate.section >= lead.section - 1e-9
                    )
                    new = candidate.direct_terms - covered
                    adds = repeats or self._share(new, query.key_terms) >= COMPLEMENT_MIN_SHARE
                if adds:
                    chosen.append(candidate)
                    covered |= candidate.covered_terms
        primary_ids = {candidate.position for candidate in primary}
        evidence = [
            self._evidence(
                candidate, rank, "primary" if candidate.position in primary_ids else "supporting"
            )
            for rank, candidate in enumerate(chosen, 1)
        ]
        if analysis.safety:
            present = {item.chunk.id for item in evidence}
            for position in self._safety_positions:
                chunk = self.corpus.chunks[position]
                if chunk.id not in present:
                    evidence.append(
                        Evidence(
                            chunk, len(evidence) + 1, 0.0, 0.0, None, None, None, True, "safety"
                        )
                    )
            if grade != "sufficient":
                grade, reason = "sufficient", "allergen safety information"
        return grade, reason, tuple(evidence)

    def _evidence(self, candidate: _Candidate, rank: int, role: EvidenceRole) -> Evidence:
        return Evidence(
            chunk=self.corpus.chunks[candidate.position],
            rank=rank,
            score=candidate.score,
            coverage=candidate.coverage,
            bm25_rank=candidate.bm25_rank,
            semantic_rank=candidate.semantic_rank,
            semantic_score=candidate.semantic_score,
            role=role,
            direct_terms=candidate.direct_terms,
        )

    def _ms(self, started: float) -> int:
        return max(0, round((self._timer() - started) * 1000))


_OFF_STATES = frozenset({"off", "disabled", "not_configured"})


def _state_name(state: str) -> str:
    return "used" if state == "reused" else state


def _supported(candidate: _Candidate) -> bool:
    if candidate.bm25_rank is not None and candidate.coverage >= EVIDENCE_MIN_COVERAGE:
        return True
    return candidate.semantic_z is not None and candidate.semantic_z >= EVIDENCE_MIN_Z


def _z_scores(scores: np.ndarray, allowed: np.ndarray) -> np.ndarray:
    values = scores[allowed]
    if values.size < 2:
        return np.zeros_like(scores)
    std = float(values.std())
    if std < 1e-9:
        return np.zeros_like(scores)
    return (scores - float(values.mean())) / std


def _analysis_detail(analysis: QueryAnalysis) -> str:
    parts = [analysis.decision]
    if analysis.topics:
        parts.append("topics " + ", ".join(sorted(analysis.topics)))
    if analysis.dish_ids:
        parts.append(f"{len(analysis.dish_ids)} dish(es)")
    if analysis.safety:
        parts.append("allergy")
    if analysis.tool_needs:
        parts.append("live data " + ", ".join(analysis.tool_needs))
    return "; ".join(parts)


def _filter_detail(filters: MetadataFilter) -> str:
    return ", ".join(f"{key}={value}" for key, value in filters.describe().items())
