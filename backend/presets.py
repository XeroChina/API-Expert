# -*- coding: utf-8 -*-
"""常见 OpenAI 兼容提供商预设。所有上游统一走 OpenAI Chat Completions 协议。"""

PRESETS = [
    {
        "key": "custom",
        "label": "自定义 / 中转站（任意 OpenAI 兼容）",
        "base_url": "",
        "models": [],
        "hint": "填写服务商给你的接口地址，一般以 /v1 结尾",
        "icon": "🔧",
    },
    {
        "key": "openai",
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-4o-mini", "gpt-4o", "gpt-4.1", "o4-mini"],
        "icon": "🤖",
    },
    {
        "key": "deepseek",
        "label": "DeepSeek 深度求索",
        "base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "icon": "🐋",
    },
    {
        "key": "moonshot",
        "label": "Kimi 月之暗面",
        "base_url": "https://api.moonshot.cn/v1",
        "models": ["moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0711-preview"],
        "icon": "🌙",
    },
    {
        "key": "zhipu",
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-4-flash", "glm-4-plus", "glm-4.5-air"],
        "icon": "🧠",
    },
    {
        "key": "dashscope",
        "label": "阿里云百炼 通义千问（兼容模式）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-plus", "qwen-turbo", "qwen-max"],
        "icon": "☁️",
    },
    {
        "key": "siliconflow",
        "label": "SiliconFlow 硅基流动",
        "base_url": "https://api.siliconflow.cn/v1",
        "models": ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct"],
        "icon": "🌊",
    },
    {
        "key": "openrouter",
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "models": ["openai/gpt-4o-mini", "anthropic/claude-3.5-sonnet", "google/gemini-2.0-flash-001"],
        "icon": "🛣️",
    },
    {
        "key": "gemini",
        "label": "Google Gemini（OpenAI 兼容端点）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "models": ["gemini-2.0-flash", "gemini-2.5-flash", "gemini-2.5-pro"],
        "icon": "✨",
    },
    {
        "key": "ollama",
        "label": "本地 Ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "models": ["qwen2.5:7b", "llama3.1:8b"],
        "hint": "需本机已运行 Ollama，模型列表以 ollama list 为准",
        "icon": "🦙",
    },
]


def find_preset(key: str):
    for p in PRESETS:
        if p["key"] == key:
            return p
    return PRESETS[0]
