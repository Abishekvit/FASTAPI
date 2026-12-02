# Till now we did injestion - Taking documents - creating chunks - making vector embedding - storing it
# Then we moved to retirval, retrieving k closest or using HNSW to find it out
# Then synthesis we did 
# this was Simple RAG

# We are using TruLens as a triad to evaluate three things
# triad is nothing but a set of unrelated things
# Groundedness : Is it actually using content i gave it or hallucinating
# Context relevance : is the retrived content correct
# Answer relevance : is the generated answer meaningful

#Sentence window retrieval
#as only one line doesnt give us context
import os
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
import asyncio
import hashlib
import re
from functools import lru_cache

import pymupdf
import pytesseract
from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from google import genai
from google.genai import types
from sqlalchemy import Text, and_, cast, func, or_
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.orm import Session
from trulens.apps.app import TruApp
from trulens.core.otel.instrument import instrument
from trulens.otel.semconv.trace import SpanAttributes
from ..rag_eval import RAG_TRIAD, session
from .. import models, oauth2, schemas
from ..chunking import split_sentences
from ..config import settings
from ..database import get_db
from ..rag_eval import RAG_TRIAD
from .vector import embed_texts


#pip install sentence transforfrom sentence_transformers import CrossEncoder
from sentence_transformers import CrossEncoder


router = APIRouter(prefix="/adv_rag", tags=["Advanced_Rag"])

BATCH = 50
WINDOW_SIZE = 2
CANDIDATE_POOL = 20

@lru_cache(maxsize=1)
def get_reranker() -> CrossEncoder:
    return CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")
#lru cache is used to signify memoisation of object it stores it and as maxsize is 1 , if it is called twice, the previous object will be removed and new object comes in 

@lru_cache(maxsize=1)
def get_client() -> genai.Client:
    return genai.Client(api_key=settings.gemini_api_key)


def clean(t: str) -> str:
    t = re.sub(r"-\n(\w)", r"\1", t)
    return re.sub(r"[ \t]+", " ", t).strip()


def extract_sentences_from_pdf(data: bytes) -> list[tuple[int, str]]:
    pdf = pymupdf.open(stream=data, filetype="pdf")
    extracted: list[tuple[int, str]] = []

    for pno, page in enumerate(pdf, start=1):
        raw_text = page.get_text()
        if len(raw_text.strip()) < 50:
            raw_text = pytesseract.image_to_string(
                page.get_pixmap(dpi=300).pil_image()
            )
        #split sentences using for sentence window retrieval
        for sentence in split_sentences(clean(raw_text)):
            cleaned = sentence.strip()
            if cleaned:
                extracted.append((pno, cleaned))

    return extracted


@router.post("/", status_code=status.HTTP_201_CREATED, response_model=schemas.DocumentUploadOut)
async def upload(
    file: UploadFile,
    db: Session = Depends(get_db),
    current_user=Depends(oauth2.get_current_user),
):
    data = await file.read()
    file_hash = hashlib.sha256(data).hexdigest()

    if db.query(models.Document).filter_by(file_hash=file_hash, owner_id=current_user.id).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "Already uploaded")

    page_sentences = await asyncio.to_thread(extract_sentences_from_pdf, data)
    if not page_sentences:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "No text found (scanned PDF? needs OCR)",
        )

    doc = models.Document(
        filename=file.filename,
        file_hash=file_hash,
        owner_id=current_user.id,
    )
    db.add(doc)
    db.flush()

    rows = [
        models.Chunk(
            document_id=doc.id,
            page=pno,
            chunk_index=idx,
            content=sentence,
        )
        for idx, (pno, sentence) in enumerate(page_sentences)
    ]

    for i in range(0, len(rows), BATCH):
        batch = rows[i : i + BATCH]
        vectors = await asyncio.to_thread(embed_texts, [r.content for r in batch])
        for row, vec in zip(batch, vectors):
            row.embedding = vec

    db.add_all(rows)
    db.commit()
    return {"document_id": doc.id, "chunks": rows}


class SentenceWindowRAG:
    def __init__(self, db: Session, user_id: int, limit: int, client: genai.Client):
        self.db = db
        self.user_id = user_id
        self.limit = limit
        self.client = client
        self.last_chunks: list[models.Chunk] = []
    
    
    #basically re-writing query step 
    @instrument()
    def rewrite_query(self, query: str) -> str:
        prompt = f"""Rewrite the question as a concise standalone search query.
Expand abbreviations, add likely keywords, keep the original meaning.
Return only the rewritten query.

Question: {query}"""
        try:
            r = self.client.models.generate_content(
                model="gemini-3.1-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0),
            )
            return (r.text or query).strip()
        except Exception:
            return query

            
    @instrument(
        span_type=SpanAttributes.SpanType.RETRIEVAL,
        attributes={
            SpanAttributes.RETRIEVAL.QUERY_TEXT: "query",
            SpanAttributes.RETRIEVAL.RETRIEVED_CONTEXTS: "return",
        },
        #instrument is a decorator function of trulens, which gives access at various points of execution
        # we are saying query text to be stored in this name, using query , and retrived context same whatver is returned by the underlying function as it
    )

    def retrieve_context(self, query: str) -> list[str]:
        C, D = models.Chunk, models.Document
        qv = embed_texts([query], "RETRIEVAL_QUERY")[0]

        tsq = cast(
            func.replace(
                cast(func.plainto_tsquery("english", query), Text),
                " & ",
                " | ",
            ),
            TSQUERY,
        )

        base = (
            self.db.query(C.id)
            .join(D, D.id == C.document_id)
            .filter(D.owner_id == self.user_id)
        )

        vec_ids = [
            r.id
            for r in base.filter(C.embedding.isnot(None))
            .order_by(C.embedding.cosine_distance(qv))
            .limit(CANDIDATE_POOL)
        ]
        fts_ids = [
            r.id
            for r in base.filter(C.search_tsv.op("@@")(tsq))
            .order_by(func.ts_rank_cd(C.search_tsv, tsq).desc())
            .limit(CANDIDATE_POOL)
        ]

        scores: dict[int, float] = {}
        for ids, weight in ((vec_ids, 1.0), (fts_ids, 1.0)):
            for rank, cid in enumerate(ids, start=1):
                scores[cid] = scores.get(cid, 0.0) + weight / (60 + rank)

        cand_ids = sorted(scores, key=scores.get, reverse=True)[:CANDIDATE_POOL]
        cand = {c.id: c for c in self.db.query(C).filter(C.id.in_(cand_ids)).all()}
        cand_ids = [i for i in cand_ids if i in cand]
        if cand_ids:
            rr = get_reranker().predict([(query, cand[i].content) for i in cand_ids])
            cand_ids = [i for i, _ in sorted(zip(cand_ids, rr), key=lambda x: -x[1])]
        top_ids = cand_ids[: self.limit]
        # it takes the hybrid search result and uses transformer object function get_reranker to give a score of relevance to rerank
        if not top_ids:
            self.last_chunks = []
            return []
        # this part uses transformer to rearrange the top_ids

        anchor_map = {
            c.id: c for c in self.db.query(C).filter(C.id.in_(top_ids)).all()
        }
        anchors = [anchor_map[cid] for cid in top_ids if cid in anchor_map]

        window_filters = [
            and_(
                C.document_id == a.document_id,
                C.chunk_index.between(
                    max(0, a.chunk_index - WINDOW_SIZE),
                    a.chunk_index + WINDOW_SIZE,
                ),
            )
            for a in anchors
        ]

        nearby = (
            self.db.query(C, D.filename)
            .join(D, D.id == C.document_id)
            .filter(or_(*window_filters))
            .order_by(C.document_id, C.chunk_index)
            .all()
        )

        merged_chunks: list[models.Chunk] = []
        cur: models.Chunk | None = None
        prev_doc: int | None = None
        prev_idx: int | None = None

        for row, filename in nearby:
            if row.document_id == prev_doc and row.chunk_index == prev_idx + 1:
                cur.content += f" {row.content}"
            else:
                if cur is not None:
                    merged_chunks.append(cur)
                cur = C(
                    id=row.id,
                    document_id=row.document_id,
                    page=row.page,
                    chunk_index=row.chunk_index,
                    content=f"[{filename} | Page {row.page}]\n{row.content}",
                )
            prev_doc, prev_idx = row.document_id, row.chunk_index

        if cur is not None:
            merged_chunks.append(cur)

        self.last_chunks = merged_chunks
        return [c.content for c in merged_chunks]

    @instrument()
    # to find latency of answer generation
    def generate_answer(self, query: str, contexts: list[str]) -> str:
        if not contexts:
            return "I couldn't find any relevant information in your uploaded documents to answer this question."

        context_str = "\n\n".join(
            f"Source {i + 1}:\n{ctx}" for i, ctx in enumerate(contexts)
        )
        prompt = f"""Answer the user's question using ONLY the provided context.

CONTEXT:
{context_str}

QUESTION:
{query}

Instructions:
1. Answer strictly using the provided context.
2. Do not invent or assume information outside the context.
3. If the answer is not available in the context, explicitly say so.
4. Give a clear, concise, and well-structured answer."""

        response = self.client.models.generate_content(
            model="gemini-3.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.2),
        )
        if not response.text:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                "Gemini failed to generate an answer",
            )
        return response.text

    @instrument()
    # this instruments wraps previous 2 instruments - query - context - answer
    def query(self, query: str) -> str:
        rewritten = self.rewrite_query(query)
        # rewriting query step
        contexts = self.retrieve_context(rewritten)
        return self.generate_answer(query, contexts)
    

@router.post("/rag", response_model=schemas.RAGResponse)
def search(
    body: schemas.ProjectSearch,
    db: Session = Depends(get_db),
    current_user=Depends(oauth2.get_current_user),
    client: genai.Client = Depends(get_client),
):
    clean_query = body.query.strip()
    if not clean_query:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Query cannot be empty",
        )

    rag_app = SentenceWindowRAG(
        db=db,
        user_id=current_user.id,
        limit=body.limit,
        client=client,
    )

    tru_recorder = TruApp(
        rag_app,
        app_name="SentenceWindow_RAG",
        app_version=f"v3_rerank_window_{WINDOW_SIZE}",
        feedbacks=RAG_TRIAD,
    )
    # true app understands decorators and uses it in correct way

    with tru_recorder:
        answer = rag_app.query(clean_query)

    tru_recorder.wait_for_feedback_results()
    session.force_flush()
    return {
        "answer": answer,
        "chunks": rag_app.last_chunks,
    }

#reranking and query rewriting
#reranking focuses on difference between earlier when we used bi-encoders to find vector embeddign of query and docmuents and compare to find top 10 or 50 out of millions
# now we will rerank the top 50 by putting it into cross encoders where query and documents are put into same transformer and compression layer gives the releveance score
#query rewriting is optimizing query before retrieval

# also we give trulens the actual query and not optimized, because optimized can lead to false positives sometimes