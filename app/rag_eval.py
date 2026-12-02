import os
import numpy as np
from trulens.core import Metric, Selector, TruSession
from trulens.providers.litellm import LiteLLM
from .config import settings

os.environ["GEMINI_API_KEY"] = settings.gemini_api_key
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

# Initialize TruLens session (creates local default.sqlite)
from pathlib import Path
DB = Path(__file__).resolve().parent.parent / "trulens.sqlite"
session = TruSession(database_url=f"sqlite:///{DB}")

# Use LiteLLM + Gemini to avoid GoogleEndpoint's Pydantic additionalProperties schema bug
provider = LiteLLM(model_engine="gemini/gemini-3.1-flash-lite")

# 1. Groundedness: Does the generated answer stick strictly to the retrieved sentence windows?
f_groundedness = Metric(
    implementation=provider.groundedness_measure_with_cot_reasons,
    name="Groundedness",
    selectors={
        "source": Selector.select_context(collect_list=True),
        "statement": Selector.select_record_output(),
        # record input get input from the prompt, which includes the question and context
    },
)

# 2. Context Relevance: Are the stitched sentence windows relevant to the user's question?
f_context_relevance = Metric(
    implementation=provider.context_relevance_with_cot_reasons,
    name="Context Relevance",
    selectors={
        "question": Selector.select_record_input(),
        "context": Selector.select_context(collect_list=False),
    },
    agg=np.mean,
)

# 3. Answer Relevance: Does the final response directly answer the user's question?
f_answer_relevance = Metric(
    implementation=provider.relevance_with_cot_reasons,
    name="Answer Relevance",
    selectors={
        "prompt": Selector.select_record_input(),
        "response": Selector.select_record_output(),
    },
)

RAG_TRIAD = [f_groundedness, f_context_relevance, f_answer_relevance]