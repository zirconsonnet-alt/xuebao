"""雪豹大语言模型的唯一供应商约束。"""

DEFAULT_LLM_MODEL = "deepseek-flash"
DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"


def is_deepseek_llm_model(model: str) -> bool:
    return isinstance(model, str) and model.startswith("deepseek-") and "/" not in model
