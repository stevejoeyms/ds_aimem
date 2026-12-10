"""LLM 调用层（仅用于提取与查询扩展）：OpenAI 兼容 chat/completions，零第三方依赖。

配置解析（通用，不绑死供应商；优先级从高到低）：
1) 环境变量 AIMEM_LLM_BASE_URL / AIMEM_LLM_API_KEY / AIMEM_LLM_MODEL / AIMEM_LLM_PROVIDER
   -- DSH 挂载 MCP 时经 cordis.patch.yml 的 env 注入，换模型只改 DSH 配置；
2) ~/.aimem/config.json 的 llm.base_url / llm.api_key（显式直连）；
3) llm.provider（或 env AIMEM_LLM_PROVIDER）-> 读 DeepSeek Harness 供应商注册表：
   ~/.dsh/profiles/*/cordis.patch.yml 与 ~/.dsh/*.yml 的 provider 块
   （baseURL / apiKeyEnv / models）+ ~/.dsh/.credentials.yaml 的 key 值。
   key 只在内存中使用，不写进 aimem 配置。

任何失败抛 LLMError，调用方必须降级，规则管道不受影响。
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path


class LLMError(Exception):
    pass


_CACHE: dict = {}
FENCE = chr(96) * 3


def clear_cache() -> None:
    _CACHE.clear()


def _dsh_home() -> Path:
    # A portable Harness keeps its profile outside the user home.
    return Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")


def scan_provider_blocks(text: str) -> dict:
    """宽松扫描 yml 里的 provider 块：name -> {base_url, api_key_env, models[]}。

    只认“无值键 + 缩进子块”结构（nova:/dnova:/openrouter: ...），列表项不误判。
    """
    out: dict = {}
    lines = text.splitlines()
    i, n = 0, len(lines)
    while i < n:
        m = re.match(r"^(\s*)([A-Za-z0-9_.-]+):\s*$", lines[i])
        if not m:
            i += 1
            continue
        name, ind = m.group(2), len(m.group(1))
        info = {"base_url": None, "api_key_env": None, "models": []}
        j = i + 1
        while j < n:
            l2 = lines[j]
            if l2.strip() and (len(l2) - len(l2.lstrip())) <= ind:
                break
            kv = re.match(r"^\s*-(?:\s*id)?\s*:\s*['\"]?([A-Za-z0-9_.\-]+)['\"]?\s*$", l2)
            if kv:
                info["models"].append(kv.group(1))
            kv2 = re.match(
                r"^\s*(baseURL|baseUrl|base_url|apiKeyEnv|api_key_env)\s*:\s*['\"]?([^'\"\s#]+)", l2)
            if kv2:
                k = kv2.group(1).lower().replace("_", "")
                if k.endswith("url"):
                    info["base_url"] = kv2.group(2)
                else:
                    info["api_key_env"] = kv2.group(2)
            j += 1
        if info["base_url"]:
            prev = out.get(name)
            if prev:
                prev["models"] = (prev.get("models") or []) + info["models"]
                prev["base_url"] = prev.get("base_url") or info["base_url"]
                prev["api_key_env"] = prev.get("api_key_env") or info["api_key_env"]
            else:
                out[name] = info
        i += 1
    return out


def dsh_providers() -> dict:
    """收集 DSH 配置文件里的全部 provider 块（用户 patch 优先）。"""
    blocks: dict = {}
    home = _dsh_home()
    files: list = []
    try:
        files += sorted(home.glob("profiles/*/cordis.patch.yml"))
        files += sorted(home.glob("*.yml")) + sorted(home.glob("*.yaml"))
    except Exception:
        pass
    for f in files:
        try:
            if f.stat().st_size > 200_000:
                continue
            for name, info in scan_provider_blocks(
                    f.read_text(encoding="utf-8", errors="replace")).items():
                blocks.setdefault(name, info)
        except Exception:
            continue
    return blocks


def _dsh_credentials() -> dict:
    """读 ~/.dsh/.credentials.yaml 的 refs（大写环境变量名 -> key 值）。"""
    p = _dsh_home() / ".credentials.yaml"
    out: dict = {}
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Z][A-Z0-9_]{3,})\s*:\s*(\S+)\s*$", line)
        if m and m.group(1) not in out:
            out[m.group(1)] = m.group(2)
    return out


def resolve(llm_cfg: dict, *, provider: str = None, model: str = None) -> dict:
    """解析出 {base_url, api_key, model}；解析不了抛 LLMError。结果带缓存。

    provider/model 是单次调用的显式覆盖（“这次换别的模型”），优先级高于环境
    变量与配置；只覆盖本次调用，不写回任何配置。
    """
    llm_cfg = llm_cfg or {}
    env = os.environ
    want_provider = (provider or "").strip()
    want_model = (model or "").strip()
    ck = (llm_cfg.get("provider"), llm_cfg.get("base_url"), llm_cfg.get("api_key"),
          llm_cfg.get("model"), want_provider, want_model,
          env.get("AIMEM_LLM_PROVIDER"), env.get("AIMEM_LLM_BASE_URL"),
          env.get("AIMEM_LLM_API_KEY"), env.get("AIMEM_LLM_MODEL"))
    if ck in _CACHE:
        return _CACHE[ck]

    if want_provider:
        # 显式 provider 压过 env/config 的 base_url+key：仍走 DSH 注册表取地址与
        # key，key 只在内存里用。
        base, key = "", ""
        model = want_model or llm_cfg.get("model") or ""
        provider = want_provider
    else:
        base = (env.get("AIMEM_LLM_BASE_URL") or llm_cfg.get("base_url") or "").rstrip("/")
        key = env.get("AIMEM_LLM_API_KEY") or llm_cfg.get("api_key") or ""
        model = want_model or env.get("AIMEM_LLM_MODEL") or llm_cfg.get("model") or ""
        provider = env.get("AIMEM_LLM_PROVIDER") or llm_cfg.get("provider") or ""

    if not base:
        if not provider:
            raise LLMError(
                "llm 未配置：需要 base_url/api_key 或 provider"
                "（env AIMEM_LLM_PROVIDER / config llm.provider，如 dnova）")
        blocks = dsh_providers()
        info = blocks.get(provider)
        if not info or not info.get("base_url"):
            raise LLMError("DSH 配置里找不到 provider %r（可用: %s）"
                           % (provider, sorted(blocks)))
        base = info["base_url"].rstrip("/")
        if not model and info.get("models"):
            model = info["models"][0]
        if not key and info.get("api_key_env"):
            key = (_dsh_credentials().get(info["api_key_env"])
                   or env.get(info["api_key_env"]) or "")
    if not base:
        raise LLMError("llm.base_url 为空")
    if not key:
        raise LLMError("llm api_key 缺失（AIMEM_LLM_API_KEY / DSH credentials）")
    if not model:
        model = "DeepSeek-V4-Flash"
    out = {"base_url": base, "api_key": key, "model": model}
    _CACHE[ck] = out
    return out


def chat(llm_cfg: dict, messages: list, *, max_tokens: int = 2000,
         temperature: float = 0.2, timeout_s: int = 90,
         provider: str = None, model: str = None) -> str:
    ep = resolve(llm_cfg, provider=provider, model=model)
    body = {"model": ep["model"], "messages": messages,
            "max_tokens": int(max_tokens), "temperature": float(temperature)}
    req = urllib.request.Request(
        ep["base_url"] + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + ep["api_key"]},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=max(5, int(timeout_s))) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        raise LLMError("chat 请求失败: %s" % str(e)[:200])
    try:
        return data["choices"][0]["message"]["content"] or ""
    except Exception:
        raise LLMError("chat 响应异常: %s" % json.dumps(data, ensure_ascii=False)[:200])


def parse_json_block(text: str):
    """防御式解析模型输出里的 JSON（容忍代码围栏、前后废话、单对象）。"""
    if not text:
        return None
    t = str(text).strip()
    if t.startswith(FENCE):
        nl = t.find("\n")
        t = t[nl + 1:] if nl > 0 else t.strip(FENCE)
        if t.rstrip().endswith(FENCE):
            t = t.rstrip()[:-3]
        t = t.strip()
        for tag in ("json", "JSON"):
            if t.startswith(tag):
                t = t[len(tag):].strip()
    for opener, closer in (("[", "]"), ("{", "}")):
        i = t.find(opener)
        if i < 0:
            continue
        j = t.rfind(closer)
        if j > i:
            try:
                return json.loads(t[i:j + 1])
            except Exception:
                continue
    return None
