"""The knowledge the v2 benchmark was written and measured against, frozen.

``restaurant_eval_v2`` pins knowledge version ``5aed7262526b39e1``: the documents and
the embedding index as they were before service hours (``app.service_hours``). The
live knowledge base has changed since (the service-hours sections, the revised FAQ,
opening-hours policy and history), so the benchmark keeps verbatim copies under
``frozen/knowledge_5aed7262526b39e1``: ``docs`` (the eight documents) and ``index``
(the Gemini index built for them). Its corpus is built without the schedule's
sections and must reproduce the pinned version exactly; nothing is re-embedded.

The benchmark predates service hours too, so its sessions run on
``ALL_DAY_SCHEDULE``: every dish can be ordered at any time, as the references
assume. A benchmark of the current knowledge and hours needs a new dataset version
(see ``evaluation/README.md``).
"""

from functools import lru_cache
from pathlib import Path

from app.rag.corpus import Corpus, KnowledgeDataError, build_corpus
from app.service_hours import ALL_DAY_SCHEDULE, Clock, ServiceHours, utc_now

FROZEN_KNOWLEDGE_VERSION = "5aed7262526b39e1"
FROZEN_DIR = Path(__file__).resolve().parent / "frozen" / f"knowledge_{FROZEN_KNOWLEDGE_VERSION}"
FROZEN_DOCS_DIR = FROZEN_DIR / "docs"
FROZEN_INDEX_DIR = FROZEN_DIR / "index"


@lru_cache(maxsize=1)
def frozen_corpus() -> Corpus:
    """The v2 benchmark's corpus. Raises ``KnowledgeDataError`` if it does not reproduce
    the pinned knowledge version."""
    corpus = build_corpus(FROZEN_DOCS_DIR, schedule=None)
    if corpus.version != FROZEN_KNOWLEDGE_VERSION:
        raise KnowledgeDataError(
            f"the frozen corpus is version {corpus.version}, not {FROZEN_KNOWLEDGE_VERSION}"
        )
    return corpus


def benchmark_service_hours(clock: Clock = utc_now) -> ServiceHours:
    """Service hours for benchmark sessions: every dish at any time (see the docstring)."""
    return ServiceHours(ALL_DAY_SCHEDULE, clock=clock)
