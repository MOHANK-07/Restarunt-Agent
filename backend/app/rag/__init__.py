"""Knowledge retrieval: curated restaurant knowledge, hybrid search and grounded answers.

The assistant uses these services for knowledge questions.
``service.build_knowledge_services`` builds them at startup
(no network request, no index build) and the app keeps them in ``app.state.knowledge``.

- ``corpus``, ``menu_knowledge``, ``text``: the documents, their chunks and text handling.
- ``embeddings``, ``index``, ``__main__``: Gemini Embedding 2 client and the offline index.
- ``analysis``: query analysis, the retrieval decision, rewrite and metadata filters.
- ``semantic``: query embeddings with a bounded cache, workflow budget and cooldown.
- ``retrieval``: BM25, semantic search, RRF, reranking, relevance and corrective retrieval.
- ``answer``: at most one grounded generative call, citations, validation and fallbacks.
"""
