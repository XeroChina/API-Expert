# -*- coding: utf-8 -*-
"""免费 API 目录：内置精选条目 + 用户自定义条目（存 config）+ 测试结果缓存。

信息来源：aihot.news/free-tokens 汇总页 + 各服务商官方文档逐一核实。
额度信息核对日期见各条目 checked 字段，以服务商官网为准。
kind: "tier"=大厂免费层 | "limited"=限时免费/限免 | "keyless"=免Key公益
"""

CHECKED = "2026-12-30"

# needs_key=True  → 必须注册 API Key；未填 Key 时测试仅探测地址可达性
# needs_key=False → 免 Key 公益接口，直接真实调用测试
# base_url 为空   → 网关地址需登录控制台获取，条目标注官方文档入口
BUILTIN_FREE_CATALOG = [
    # ============ 免费 API 可调类（大厂免费层） ============
    {
        "id": "free_zhipu",
        "kind": "tier",
        "name": "智谱 BigModel（GLM-4-Flash）",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-4-flash", "glm-4.7-flash"],
        "needs_key": True,
        "quota": "GLM-4-Flash / GLM-4.7-Flash 完全免费（128K 上下文，约 30 并发）；新用户另送 2000 万 Tokens",
        "notes": "模型名带 Flash 未必免费，以官网价格页为准；国内直连",
        "signup": "https://www.bigmodel.cn",
        "checked": CHECKED,
    },
    {
        "id": "free_siliconflow",
        "kind": "tier",
        "name": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "models": [
            "Qwen/Qwen2.5-7B-Instruct",
            "Qwen/Qwen3-8B",
            "deepseek-ai/DeepSeek-R1-Distill-Qwen-7B",
        ],
        "needs_key": True,
        "quota": "免费模型 ¥0；注册送 ¥16 体验金；部分免费模型需完成实名认证",
        "notes": "免费模型限速为固定值，不随付费等级提升；国内直连",
        "signup": "https://cloud.siliconflow.cn",
        "checked": CHECKED,
    },
    {
        "id": "free_modelscope",
        "kind": "tier",
        "name": "魔搭社区 ModelScope（阿里）",
        "base_url": "https://api-inference.modelscope.cn/v1",
        "models": ["Qwen/Qwen3-8B", "deepseek-ai/DeepSeek-R1", "ZhipuAI/glm-4-9b-chat"],
        "needs_key": True,
        "quota": "每日免费调用额度 2000 次（约 200 魔粒档，以官网为准）；6 万+ 模型可选",
        "notes": "用魔搭 SDK Token 作 Key；定位轻量体验，不适合高并发生产",
        "signup": "https://modelscope.cn/my/myaccesstoken",
        "checked": CHECKED,
    },
    {
        "id": "free_intern",
        "kind": "tier",
        "name": "书生·端砚（上海AI实验室 InternLM）",
        "base_url": "https://discovery-api.intern-ai.org.cn/v1",
        "models": ["DeepSeek-V4.1-Flash-1017", "GLM-5.3", "Qwen3.8-27B"],
        "needs_key": True,
        "quota": "测试期每月送免费墨点（Token 额度），可调 DeepSeek/GLM/Qwen 等多款热门模型",
        "notes": "书生原 API 2027-01 迁移至端砚平台；在端砚控制台创建 API Key",
        "signup": "https://discovery.intern-ai.org.cn",
        "checked": CHECKED,
    },
    {
        "id": "free_dots",
        "kind": "limited",
        "name": "小红书 Dots（dots3-note-prev）",
        "base_url": "https://note3-prev-api.askdiandian.com/v1",
        "models": ["dots3-note-prev"],
        "needs_key": True,
        "quota": "限时免费（官方称暂不收费）：每 Key 限 60 次/分钟、150 万 Token/分钟",
        "notes": "280B MoE 多模态 512K 上下文，支持看图/听音频；接口地址以官方文档为准",
        "signup": "https://dots.ai/platform",
        "checked": CHECKED,
    },
    {
        "id": "free_agnes",
        "kind": "limited",
        "name": "Agnes AI（全模态免费）",
        "base_url": "https://apihub.agnes-ai.com/v1",
        "models": ["agnes-3.0-flash", "agnes-2.5-flash"],
        "needs_key": True,
        "quota": "文本 + 图片 + 视频模型均免费（仅免费密钥），限速动态调整",
        "notes": "国内站/国际站双接入点，接口地址以 wiki 文档为准；需中国站注册",
        "signup": "https://wiki.agnes-ai.com/zh-Hans/docs/overview",
        "checked": CHECKED,
    },
    {
        "id": "free_minicpm",
        "kind": "limited",
        "name": "面壁 MiniCPM（限时免费）",
        "base_url": "https://api.modelbest.cn/v1",
        "models": ["MiniCPM-OCR-1.0", "MiniCPM-V-4.7-35B-A3B"],
        "needs_key": True,
        "quota": "OCR / V4.7 系列（256K 上下文）输入输出限时免费",
        "notes": "小钢炮端侧模型厂商开放平台；限免活动以平台公告为准",
        "signup": "https://platform.modelbest.cn",
        "checked": CHECKED,
    },
    {
        "id": "free_cloudflare",
        "kind": "tier",
        "name": "Cloudflare Workers AI",
        "base_url": "https://api.cloudflare.com/client/v4/accounts/你的账户ID/ai/v1",
        "models": ["@cf/meta/llama-3.3-70b-instruct-fp8-fast", "@cf/qwen/qwen3-8b"],
        "needs_key": True,
        "quota": "每天 10,000 Neurons 免费额度（北京时间 8 点重置）",
        "notes": "base_url 中「你的账户ID」替换为 Cloudflare 账户 ID；Qwen/GPT-OSS/Llama 等可选",
        "signup": "https://developers.cloudflare.com/workers-ai/platform/pricing/",
        "checked": CHECKED,
    },
    {
        "id": "free_gemini",
        "kind": "tier",
        "name": "Google Gemini API（免费层）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "models": ["gemini-2.0-flash", "gemini-2.5-flash"],
        "needs_key": True,
        "quota": "AI Studio 免费层：按模型每分钟/每日请数限制，未用完额度 ¥0",
        "notes": "国内网络需自备代理；免费层数据可能被用于服务改进，勿传敏感内容",
        "signup": "https://aistudio.google.com/apikey",
        "checked": CHECKED,
    },
    {
        "id": "free_groq",
        "kind": "tier",
        "name": "Groq（超低延迟）",
        "base_url": "https://api.groq.com/openai/v1",
        "models": ["llama-3.3-70b-versatile", "llama-4-scout"],
        "needs_key": True,
        "quota": "全部模型免费无需信用卡；约 30 RPM / 每天 1k~14k 次（按模型不同）",
        "notes": "限额按模型独立计算，多个免费模型可叠加使用；国内需代理",
        "signup": "https://console.groq.com",
        "checked": CHECKED,
    },
    {
        "id": "free_openrouter",
        "kind": "tier",
        "name": "OpenRouter（:free 聚合）",
        "base_url": "https://openrouter.ai/api/v1",
        "models": [
            "meta-llama/llama-3.3-70b-instruct:free",
            "baidu/ernie-5.5-flash-preview:free",
        ],
        "needs_key": True,
        "quota": ":free 模型 20 次/分钟；每天 50 次（充值过 $10 提升到 1000 次/天）",
        "notes": "模型名带 :free 后缀才免费；失败请求也计入每日额度；国内需代理",
        "signup": "https://openrouter.ai",
        "checked": CHECKED,
    },
    {
        "id": "free_github",
        "kind": "tier",
        "name": "GitHub Models",
        "base_url": "https://models.github.ai/inference",
        "models": ["openai/gpt-4o-mini", "openai/gpt-4.1-mini"],
        "needs_key": True,
        "quota": "免费层约 15 次/分钟、150 次/天，按模型独立计额，次日重置",
        "notes": "用 GitHub 个人访问令牌(PAT)作 Key；模型名带厂商前缀",
        "signup": "https://github.com/settings/tokens",
        "checked": CHECKED,
    },
    {
        "id": "free_nvidia",
        "kind": "tier",
        "name": "NVIDIA NIM",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "models": ["meta/llama-3.3-70b-instruct", "qwen/qwen2.5-7b-instruct"],
        "needs_key": True,
        "quota": "免费调用，限速约 40 RPM",
        "notes": "注册 NVIDIA NGC 账号后生成 Key；国内访问部分域名可能受限",
        "signup": "https://build.nvidia.com",
        "checked": CHECKED,
    },
    {
        "id": "free_cerebras",
        "kind": "tier",
        "name": "Cerebras（极速推理）",
        "base_url": "https://api.cerebras.ai/v1",
        "models": ["llama3.1-8b", "llama-3.3-70b"],
        "needs_key": True,
        "quota": "免费层约 30 RPM / 6 万 TPM，以官网为准",
        "notes": "速度极快（专用晶圆级芯片）；国内需代理",
        "signup": "https://cloud.cerebras.ai",
        "checked": CHECKED,
    },
    # ============ 免 Key 公益接口 ============
    {
        "id": "free_bilibili",
        "kind": "keyless",
        "name": "哔哩哔哩 Index-Translate（免 Key）",
        "base_url": "https://index-translate.bilibili.com/v1",
        "models": ["index-translate-35b-a3b"],
        "needs_key": False,
        "quota": "无需注册无需 Key，图文翻译模型，OpenAI 兼容",
        "notes": "⚠️ 公益接口：B 站官方开放，稳定性无 SLA 保证；仅做翻译任务",
        "signup": "https://index-translate.bilibili.com/site/home.html",
        "checked": CHECKED,
    },
    {
        "id": "free_pollinations",
        "kind": "keyless",
        "name": "Pollinations（免 Key 公益）",
        "base_url": "https://text.pollinations.ai/openai",
        "models": ["openai", "mistral"],
        "needs_key": False,
        "quota": "无需注册无需 Key，直接调用；有速率限制",
        "notes": "⚠️ 公益接口：不稳定、响应慢，请求内容默认可能出现在公开 feed（请求体加 private:true 可避免），敏感数据勿用",
        "signup": "",
        "checked": CHECKED,
    },
    # ============ 网关地址需登录控制台获取（收录备查） ============
    {
        "id": "free_edgeone",
        "kind": "tier",
        "name": "腾讯 EdgeOne Makers（月 50 万 Token）",
        "base_url": "",
        "models": ["DeepSeek V4 Pro", "Kimi K2.6", "混元 Hy3"],
        "needs_key": True,
        "quota": "每账号每月共享 50 万 Token，仅限技术验证；兼容 OpenAI/Anthropic API",
        "notes": "网关地址需登录 EdgeOne Makers 控制台创建 Key 后获取；模型 ID 以 @ 开头",
        "signup": "https://pages.edgeone.ai/zh/document/models",
        "checked": CHECKED,
    },
    {
        "id": "free_mimo",
        "kind": "limited",
        "name": "小米 MiMo（TTS 限时免费）",
        "base_url": "",
        "models": ["MiMo-V2.5-TTS", "MiMo-V2.5-VoiceClone"],
        "needs_key": True,
        "quota": "语音合成/声音克隆每款每账号 100 次/分钟、1000 万 Token/分钟",
        "notes": "语音类接口（非 chat）；网关地址见小米 MiMo 平台文档",
        "signup": "https://mimo.mi.com/docs/zh-CN/price/pay-as-you-go",
        "checked": CHECKED,
    },
    # ============ 2026-12-30 按实测清单补充（来源：GitHub 免费 API 清单，额度以官网为准） ============
    {
        "id": "free_amd_radeon",
        "kind": "limited",
        "name": "AMD Radeon Cloud Token Factory（中国站）",
        "base_url": "https://developer.amd.com.cn/radeon/api/v1",
        "models": ["DeepSeek-V4-Flash", "DeepSeek-V4.1-Flash"],
        "needs_key": True,
        "quota": "每日北京时间 00:00（UTC+8）重置的共享模型推理额度（以 pts 计量，非一次性体验金）；常见约 20 RPM/账号、每 Key 约 8 并发",
        "notes": "不同账号 pts/天额度可能不同且会调整，以控制台模型卡为准；同时支持兼容 Anthropic Messages 的接口",
        "signup": "https://developer.amd.com.cn/radeon/tokenfactory",
        "checked": CHECKED,
    },
    {
        "id": "free_cohere",
        "kind": "tier",
        "name": "Cohere（Trial 免费层）",
        "base_url": "https://api.cohere.com/v2",
        "models": ["command-r7b-arabic", "command-r", "command-r7b", "command-a-218b", "command-a-111b"],
        "needs_key": True,
        "quota": "Trial Key 免费层（约 20 RPM，按月额度）；256K 上下文；清单收录约 10 个免费模型",
        "notes": "来源：awesome-freellm-apis 清单（2026-12-29 核对）；另提供 https://api.cohere.ai/compatibility 兼容接口",
        "signup": "https://dashboard.cohere.com/api-keys",
        "checked": CHECKED,
    },
    {
        "id": "free_opencode",
        "kind": "tier",
        "name": "OpenCode Zen（免费模型）",
        "base_url": "https://opencode.ai/zen/v1",
        "models": ["flint-v1.1-free", "muse-ember-1.1-free", "mimo-v2.6-flash-free", "deepseek-v4.1-flash-free", "iceman-free"],
        "needs_key": True,
        "quota": "免信用卡注册，约 9 个标注 free 的模型，1M 上下文（以官方列表为准）",
        "notes": "来源：awesome-freellm-apis 清单（2026-12-29 核对）；限速见官方模型页",
        "signup": "https://opencode.ai/auth",
        "checked": CHECKED,
    },
    {
        "id": "free_kilo",
        "kind": "tier",
        "name": "Kilo Code（免费模型网关）",
        "base_url": "https://api.kilo.ai/api/gateway",
        "models": ["recursive/flint-v1.0:free", "xingchen-agi/xing4.0-29b-a4b:free", "nvidia/nemotron-3.5-super-vl:free", "stealth/glyph-cluster"],
        "needs_key": True,
        "quota": "免信用卡注册；免费模型约 16 个，模型页标称约 200 次/小时、1M 上下文",
        "notes": "来源：awesome-freellm-apis 清单（2026-12-29 核对）；带 :free 后缀的模型才免费",
        "signup": "https://app.kilo.ai/profile",
        "checked": CHECKED,
    },
    {
        "id": "free_ovhcloud",
        "kind": "tier",
        "name": "OVHcloud AI Endpoints（匿名免费）",
        "base_url": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
        "models": ["qwen3.8-27b", "qwen3.6-27b", "qwen3.5-397b-a17b", "gpt-oss-120b"],
        "needs_key": True,
        "quota": "免信用卡注册，约 8 个免费模型；匿名调用约 2 RPM，262K 上下文",
        "notes": "来源：awesome-freellm-apis 清单（2026-12-29 核对）；欧洲节点，国内延迟可能较高",
        "signup": "https://www.ovhcloud.com/en/public-cloud/ai-endpoints/catalog/",
        "checked": CHECKED,
    },
    {
        "id": "free_aionlabs",
        "kind": "tier",
        "name": "Aion Labs",
        "base_url": "https://api.aionlabs.ai/v1",
        "models": ["aion-labs/aion-3.0-mini", "aion-labs/aion-3.0", "aion-labs/aion-rp-llama-3.1-8b"],
        "needs_key": True,
        "quota": "免信用卡注册；限速约 15 RPM、每天 2 万 Token（TPD）；128K 上下文",
        "notes": "来源：awesome-freellm-apis 清单（2026-12-29 核对）",
        "signup": "https://www.aionlabs.ai/app/api-keys/",
        "checked": CHECKED,
    },
    {
        "id": "free_llm7",
        "kind": "tier",
        "name": "LLM7.io（免 Key 免费聚合）",
        "base_url": "https://api.llm7.io/v1",
        "models": ["gemma4:31b", "gpt-oss:20b", "mistral-Nemo-Instruct-2407"],
        "needs_key": False,
        "quota": "免信用卡、可匿名使用（免费 Key 仅用于提高限速）；262K 上下文；对照 awesome 清单约 3 个免费模型",
        "notes": "来源：awesome-freellm-apis 清单（2026-12-29 核对）；第三方公益聚合，稳定性无 SLA 保证",
        "signup": "https://token.llm7.io",
        "checked": CHECKED,
    },
]

KIND_LABELS = {
    "tier": "免费层",
    "limited": "限时免费",
    "keyless": "免 Key 公益",
    "points": "产品内积分",
}


def builtin_entries() -> list[dict]:
    return [dict(e) for e in BUILTIN_FREE_CATALOG]


def _ensure_sections(st) -> None:
    st.config.setdefault("free_custom", [])
    st.config.setdefault("free_results", {})
    st.config.setdefault("free_overrides", {})


# C4：在线检索「更新已有条目」只允许覆盖的字段白名单（不含任何敏感信息）
OVERRIDE_FIELDS = ("quota", "notes", "signup", "checked", "kind")


def all_entries(st) -> list[dict]:
    """内置 + 自定义条目，附带最近一次测试结果；内置条目套用 free_overrides 覆盖值。"""
    _ensure_sections(st)
    results = st.config["free_results"]
    overrides = st.config.get("free_overrides") or {}
    builtin_ids = {b["id"] for b in BUILTIN_FREE_CATALOG}
    out = []
    for e in builtin_entries() + st.config["free_custom"]:
        item = dict(e)
        item["models"] = list(e.get("models") or [])
        is_custom = e["id"] not in builtin_ids
        item["custom"] = is_custom
        item.setdefault("kind", "tier")
        if not is_custom and isinstance(overrides.get(e["id"]), dict):
            ov = overrides[e["id"]]
            changed = False
            for k in OVERRIDE_FIELDS:
                if k in ov and ov[k] not in ("", None):
                    item[k] = ov[k]
                    changed = True
            item["overridden"] = changed
        else:
            item["overridden"] = False
        item["result"] = results.get(e["id"]) or None
        out.append(item)
    return out


def apply_overrides(st, updates: list) -> list[str]:
    """把在线检索里用户勾选「更新已有」的条目写入 free_overrides（只改白名单字段）。
    只接受已存在的内置条目 id；返回实际更新的条目名列表。"""
    _ensure_sections(st)
    builtin_by_id = {b["id"]: b for b in BUILTIN_FREE_CATALOG}
    overrides = st.config.setdefault("free_overrides", {})
    updated = []
    for up in (updates or [])[:80]:
        if not isinstance(up, dict):
            continue
        eid = str(up.get("id") or "").strip()
        if eid not in builtin_by_id:
            continue
        patch = {}
        for k in OVERRIDE_FIELDS:
            if k not in up:
                continue
            v = up[k]
            if v is None:
                continue
            v = str(v).strip()
            if not v:
                continue
            if k == "kind" and v not in KIND_LABELS:
                continue
            patch[k] = v[:300]
        if not patch:
            continue
        cur = dict(overrides.get(eid) or {})
        cur.update(patch)
        overrides[eid] = cur
        updated.append(builtin_by_id[eid]["name"])
    return updated


def find_entry(st, entry_id: str) -> dict | None:
    for e in all_entries(st):
        if e["id"] == entry_id:
            return e
    return None


def save_result(st, entry_id: str, result: dict) -> None:
    _ensure_sections(st)
    st.config["free_results"][entry_id] = result
    # 只保留 100 条，避免无限膨胀
    if len(st.config["free_results"]) > 100:
        st.config["free_results"] = dict(
            sorted(st.config["free_results"].items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)[:100]
        )


def add_custom(st, body: dict, strict: bool = True) -> dict:
    """新增自定义条目。strict=True 时要求 base_url 与 models 齐全（面板手工添加）；
    strict=False 用于在线检索导入（允许先入库后补地址）。"""
    _ensure_sections(st)
    import secrets
    entry = {
        "id": "free_custom_" + secrets.token_hex(4),
        "kind": body.get("kind") or "tier",
        "name": (body.get("name") or "").strip() or "自定义免费服务",
        "base_url": (body.get("base_url") or "").strip(),
        "models": [m.strip() for m in (body.get("models") or []) if m and m.strip()],
        "needs_key": bool(body.get("needs_key", True)),
        "quota": body.get("quota") or "以服务商说明为准",
        "notes": body.get("notes") or "",
        "signup": body.get("signup") or "",
        "checked": body.get("checked") or CHECKED,
    }
    if strict:
        if not entry["base_url"]:
            raise ValueError("base_url 不能为空（网关地址需登录控制台获取的服务请查看官方文档后填写）")
        if not entry["models"]:
            raise ValueError("至少填写一个模型")
    st.config["free_custom"].append(entry)
    return entry


def update_custom(st, entry_id: str, body: dict) -> dict | None:
    """编辑自定义条目（内置条目不可编辑）。"""
    _ensure_sections(st)
    for e in st.config["free_custom"]:
        if e["id"] != entry_id:
            continue
        if "name" in body and (body["name"] or "").strip():
            e["name"] = body["name"].strip()
        if "base_url" in body:
            e["base_url"] = (body["base_url"] or "").strip()
        if "models" in body:
            e["models"] = [m.strip() for m in (body["models"] or []) if m and m.strip()]
        if "needs_key" in body:
            e["needs_key"] = bool(body["needs_key"])
        if "kind" in body and body["kind"]:
            e["kind"] = body["kind"]
        if "quota" in body and body["quota"]:
            e["quota"] = body["quota"]
        if "notes" in body:
            e["notes"] = body["notes"] or ""
        if "signup" in body:
            e["signup"] = body["signup"] or ""
        if body.get("touch_checked"):
            e["checked"] = CHECKED
        return e
    return None


def remove_custom(st, entry_id: str) -> bool:
    _ensure_sections(st)
    before = len(st.config["free_custom"])
    st.config["free_custom"] = [e for e in st.config["free_custom"] if e["id"] != entry_id]
    st.config["free_results"].pop(entry_id, None)
    return len(st.config["free_custom"]) < before
