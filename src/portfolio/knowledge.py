"""Real-document BM25 + embeddings + RRF + deterministic reranking."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import numpy as np


def terms(text):
    return re.findall(r"[\w]+", text.casefold())


class Knowledge:
    def __init__(self, repository, provider, root: Path):
        self.repo, self.provider = repository, provider
        self.root = root
        self._indexed_source = None
        self._indexed_model = None
        self.documents = self._read_documents()
        self.repo.db.execute(
            "CREATE TABLE IF NOT EXISTS knowledge_vectors("
            "model TEXT, hash TEXT, vector TEXT, PRIMARY KEY(model,hash))"
        )
        self.repo.db.commit()

    def _source_stamp(self):
        path = self.root / "docs/data-model/credit-portfolio.md"
        if not path.exists():
            return None
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size

    def _model_id(self):
        return getattr(self.provider, "embedding_model", None) or (
            getattr(self.provider, "model", type(self.provider).__name__) + ":Embeddings"
        )

    def ensure_ready(self):
        """Prepare lazily; reuse an unchanged corpus/model without reindexing turns."""
        if self._indexed_model != self._model_id() or self._indexed_source != self._source_stamp():
            self.refresh()

    def _read_documents(self):
        documents = []
        # Index only substantive source documents, not tests, dialogue examples or invented revisions.
        path = self.root / "docs/data-model/credit-portfolio.md"
        if path.exists():
            text = path.read_text()
            for i, part in enumerate(re.split(r"(?=^## )", text, flags=re.M)):
                title = part.splitlines()[0].lstrip("# ").strip()
                for offset in range(0, len(part), 3500):
                    body = part[offset : offset + 3500]
                    documents.append(
                        {
                            "id": f"credit-portfolio:{i}:{offset}",
                            "title": title,
                            "text": body,
                            "source": "docs/data-model/credit-portfolio.md",
                            "revision": hashlib.sha256(text.encode()).hexdigest()[:12],
                            "hash": hashlib.sha256(body.encode()).hexdigest(),
                        }
                    )
        return documents

    def refresh(self):
        with self.repo.lock:
            import json

            source_stamp = self._source_stamp()
            self.documents = self._read_documents()
            now = datetime.now(UTC).isoformat()
            self.repo.db.execute(
                "CREATE TABLE IF NOT EXISTS knowledge_editions(revision TEXT, valid_from TEXT PRIMARY KEY, valid_to TEXT, documents TEXT)"
            )
            revision = self.documents[0]["revision"] if self.documents else None
            if revision is None:
                self.repo.db.execute(
                    "UPDATE knowledge_editions SET valid_to=? WHERE valid_to IS NULL", (now,)
                )
                self.repo.db.commit()
            if (
                revision
                and not self.repo.db.execute(
                    "SELECT 1 FROM knowledge_editions WHERE revision=? AND valid_to IS NULL",
                    (revision,),
                ).fetchone()
            ):
                self.repo.db.execute(
                    "UPDATE knowledge_editions SET valid_to=? WHERE valid_to IS NULL", (now,)
                )
                self.repo.db.execute(
                    "INSERT INTO knowledge_editions VALUES(?,?,NULL,?)",
                    (revision, now, json.dumps(self.documents, ensure_ascii=False)),
                )
                self.repo.db.commit()

            model = getattr(self.provider, "embedding_model", None) or (
                getattr(self.provider, "model", type(self.provider).__name__) + ":Embeddings"
            )
            vectors = {}
            for row in self.repo.db.execute(
                "SELECT * FROM knowledge_vectors WHERE model=?", (model,)
            ):
                vectors[row["hash"]] = json.loads(row["vector"])
            archived = [
                doc
                for row in self.repo.db.execute("SELECT documents FROM knowledge_editions")
                for doc in json.loads(row["documents"])
            ]
            missing = list({d["hash"]: d for d in archived if d["hash"] not in vectors}.values())
            if missing:
                embedded = self.provider.embed([d["text"] for d in missing])
                if len(embedded) != len(missing):
                    raise ValueError("Неполный ответ эмбеддера")
                for doc, vector in zip(missing, embedded):
                    vectors[doc["hash"]] = vector
                    self.repo.db.execute(
                        "INSERT OR REPLACE INTO knowledge_vectors VALUES(?,?,?)",
                        (model, doc["hash"], json.dumps(vector)),
                    )
                self.repo.db.commit()
            self._indexed_model = model
            self._indexed_source = source_stamp
            return len(missing)

    def search(self, query: str, limit=4, as_of=None, planner_only=False):
        import json

        documents = self.documents
        if as_of:
            moment = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            moment = moment.astimezone(UTC)
            row = self.repo.db.execute(
                "SELECT documents FROM knowledge_editions WHERE valid_from<=? AND (valid_to IS NULL OR valid_to>?) ORDER BY valid_from DESC LIMIT 1",
                (moment.isoformat(), moment.isoformat()),
            ).fetchone()
            if row is None:
                raise ValueError("Нет зарегистрированной редакции на указанную дату")
            documents = json.loads(row["documents"])

        if planner_only:
            documents = [doc for doc in documents if "<!-- planner:" in doc["text"]]
        model = getattr(self.provider, "embedding_model", None) or (
            getattr(self.provider, "model", type(self.provider).__name__) + ":Embeddings"
        )
        vectors = {
            row["hash"]: json.loads(row["vector"])
            for row in self.repo.db.execute(
                "SELECT * FROM knowledge_vectors WHERE model=?", (model,)
            )
        }
        if not documents or any(doc["hash"] not in vectors for doc in documents):
            raise ValueError("Поисковый индекс ещё не подготовлен; дождитесь фонового обновления")
        query_vector = np.array(self.provider.embed([query])[0], dtype=float)
        qnorm = np.linalg.norm(query_vector)
        if not qnorm:
            raise ValueError("Пустой вектор запроса")
        tokens = [terms(d["text"]) for d in documents]
        average = sum(map(len, tokens)) / len(tokens)
        qwords = terms(query)
        lexical, semantic = [], []
        for i, words in enumerate(tokens):
            freq, score = Counter(words), 0.0
            for word in qwords:
                df = sum(word in doc for doc in tokens)
                idf = math.log(1 + (len(tokens) - df + 0.5) / (df + 0.5))
                tf = freq[word]
                score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(words) / average))
            lexical.append(score)
            vector = np.array(vectors[documents[i]["hash"]], dtype=float)
            if vector.shape != query_vector.shape:
                raise ValueError("Изменилась размерность эмбеддингов; обновите индекс")
            semantic.append(
                float(vector @ query_vector / max(np.linalg.norm(vector) * qnorm, 1e-12))
            )
        lex_order = sorted(range(len(tokens)), key=lambda i: (-lexical[i], i))[:20]
        sem_order = sorted(range(len(tokens)), key=lambda i: (-semantic[i], i))[:20]
        ranks = [
            dict((i, rank + 1) for rank, i in enumerate(order)) for order in (lex_order, sem_order)
        ]
        candidates = set(lex_order) | set(sem_order)
        scores = {}
        for i in candidates:
            rrf = sum(1 / (60 + r[i]) for r in ranks if i in r)
            exact = sum(word in terms(documents[i]["title"]) for word in qwords)
            rerank = rrf + 0.6 * semantic[i] + 0.05 * math.log1p(lexical[i]) + 0.1 * exact
            scores[i] = (rrf, rerank)
        best = sorted(candidates, key=lambda i: (-scores[i][1], i))[:limit]
        return [
            documents[i]
            | {
                "lexical": lexical[i],
                "semantic": semantic[i],
                "rrf": scores[i][0],
                "rerank": scores[i][1],
            }
            for i in best
        ]

    def planning_context(self, query: str, budget=1800):
        """Select bounded source cards; corpus vectors are prepared by refresh."""
        cards = [doc for doc in self.documents if "<!-- planner:" in doc["text"]]
        if not cards:
            return []
        explicit = [
            doc
            for doc in cards
            if re.search(re.search(r"<!-- planner: (.*?) -->", doc["text"]).group(1), query, re.I)
        ]
        ranked = self.search(query, limit=len(cards), planner_only=True)
        selected, used = [], set()
        for doc in [*explicit, *ranked]:
            if doc["hash"] in used:
                continue
            body = re.sub(r"<!-- planner: .*? -->", "", doc["text"]).strip()
            if sum(len(item["text"]) for item in selected) + len(body) > budget:
                continue
            selected.append(
                {key: doc[key] for key in ("id", "source", "revision", "hash")} | {"text": body}
            )
            used.add(doc["hash"])
            if len(selected) == 3:
                break
        return selected
