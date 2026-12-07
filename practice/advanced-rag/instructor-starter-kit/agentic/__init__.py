"""Gate D integrated Agentic RAG (separate from the Gate B/C /api/query path, which is unchanged).

Modules:
  harness     run limits, per-node gates, error classes, usage/cost accounting (the control structure of a run)
  store       run/thread state, call ledger, cumulative usage caps, checkpoints, memory (SQLite local / Supabase REST)
  checkpoint  LangGraph BaseCheckpointSaver over the store (persistent checkpoints, resume in another process)
  retrieval   LangChain Embeddings/BaseRetriever, hybrid search (vector + keyword), RRF, rerank, evidence selection
  context     context token budget, extractive compression, working-memory references
  chains      LangChain Runnable answer chain with structured ANSWER / PARTIAL / ABSTAIN output
  verify      grounding checks: citation ids, unsupported numbers / legal claims, material disclosure
  tools       read-only tools with per-role permissions (shared by the agents and the MCP server)
  agents      planner, retrieval subagent (own LangGraph subgraph), evidence, answer and verification agents
  graph       the main LangGraph StateGraph and the run service (start / resume / cancel / status / stream)
  tracing     LangSmith tracing gate (off by default; synthetic material only), redaction, feedback
  mcp_server  MCP server (stdio locally, stateless streamable HTTP behind auth in the API)
"""
