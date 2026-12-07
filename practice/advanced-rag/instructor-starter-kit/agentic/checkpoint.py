"""LangGraph checkpointer over the agent store (SQLite locally, Supabase REST in LIVE): a real `BaseCheckpointSaver`
(get_tuple / list / put / put_writes / get_next_version), so `graph.invoke(None, {"configurable": {"thread_id": ...}})`
resumes a run in another process from the last saved super-step.

Storage: one row per checkpoint (the whole checkpoint, channel values included, serialized with LangGraph's own
serializer and base64-encoded) and one row per pending write. Semantics follow InMemorySaver: regular writes of a
task are not overwritten (idempotent replay); special writes (errors, interrupts: negative index) are replaced.
This is NOT an execution log: the run events are stored separately (store.put_event).
"""
from __future__ import annotations

import base64
import json
import random
from typing import Any, Iterator, Sequence

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (WRITES_IDX_MAP, BaseCheckpointSaver, ChannelVersions, Checkpoint,
                                       CheckpointMetadata, CheckpointTuple, get_checkpoint_id, get_checkpoint_metadata)


def _enc(typed: tuple[str, bytes]) -> tuple[str, str]:
    return typed[0], base64.b64encode(typed[1]).decode()


def _dec(t: str, v: str) -> tuple[str, bytes]:
    return t, base64.b64decode(v)


class StoreCheckpointSaver(BaseCheckpointSaver):
    def __init__(self, store, *, serde=None):
        super().__init__(serde=serde)
        self.store = store

    # ---- read ----
    def _tuple(self, row: dict) -> CheckpointTuple:
        thread_id, ns, cid = row["thread_id"], row["checkpoint_ns"], row["checkpoint_id"]
        checkpoint = self.serde.loads_typed(_dec(row["type"], row["checkpoint"]))
        writes = self.store.get_writes(thread_id, ns, cid)
        meta = row["metadata"] if isinstance(row["metadata"], dict) else json.loads(row["metadata"])
        return CheckpointTuple(
            config={"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": cid}},
            checkpoint=checkpoint,
            metadata=meta,
            pending_writes=[(w["task_id"], w["channel"], self.serde.loads_typed(_dec(w["type"], w["value"]))) for w in writes],
            parent_config=({"configurable": {"thread_id": thread_id, "checkpoint_ns": ns,
                                             "checkpoint_id": row["parent_checkpoint_id"]}}
                           if row.get("parent_checkpoint_id") else None))

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        c = config["configurable"]
        row = self.store.get_checkpoint(c["thread_id"], c.get("checkpoint_ns", ""), get_checkpoint_id(config))
        return self._tuple(row) if row else None

    def list(self, config: RunnableConfig | None, *, filter: dict[str, Any] | None = None,
             before: RunnableConfig | None = None, limit: int | None = None) -> Iterator[CheckpointTuple]:
        if config is None:
            raise ValueError("listing checkpoints needs a thread_id (no cross-thread listing)")
        c = config["configurable"]
        rows = self.store.list_checkpoints(c["thread_id"], c.get("checkpoint_ns"), checkpoint_id=get_checkpoint_id(config),
                                           before=get_checkpoint_id(before) if before else None,
                                           limit=None if filter else limit)
        n = 0
        for row in rows:
            meta = row["metadata"] if isinstance(row["metadata"], dict) else json.loads(row["metadata"])
            if filter and not all(meta.get(k) == v for k, v in filter.items()):
                continue
            yield self._tuple(row)
            n += 1
            if limit and n >= limit:
                return

    # ---- write ----
    def put(self, config: RunnableConfig, checkpoint: Checkpoint, metadata: CheckpointMetadata,
            new_versions: ChannelVersions) -> RunnableConfig:
        c = config["configurable"]
        thread_id, ns = c["thread_id"], c.get("checkpoint_ns", "")
        t, data = _enc(self.serde.dumps_typed(checkpoint))
        meta = json.loads(json.dumps(get_checkpoint_metadata(config, metadata), default=str, ensure_ascii=False))
        self.store.put_checkpoint({"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": checkpoint["id"],
                                   "parent_checkpoint_id": c.get("checkpoint_id"), "type": t, "checkpoint": data,
                                   "metadata": meta})
        return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": checkpoint["id"]}}

    def put_writes(self, config: RunnableConfig, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = "") -> None:
        c = config["configurable"]
        base = {"thread_id": c["thread_id"], "checkpoint_ns": c.get("checkpoint_ns", ""), "checkpoint_id": c["checkpoint_id"],
                "task_id": task_id, "task_path": task_path}
        regular, special = [], []
        for idx, (channel, value) in enumerate(writes):
            i = WRITES_IDX_MAP.get(channel, idx)
            t, v = _enc(self.serde.dumps_typed(value))
            (special if i < 0 else regular).append({**base, "idx": i, "channel": channel, "type": t, "value": v})
        self.store.put_writes(regular, overwrite=False)   # replayed task writes are never overwritten
        self.store.put_writes(special, overwrite=True)

    def get_next_version(self, current: str | None, channel: None) -> str:
        if current is None:
            v = 0
        elif isinstance(current, int):
            v = current
        else:
            v = int(current.split(".")[0])
        return f"{v + 1:032}.{random.random():016}"

    def delete_thread(self, thread_id: str) -> None:
        raise NotImplementedError("checkpoints are retained (no delete privilege in the PoC schema)")
