"""LLM 调用层（仅用于提取、查询扩展与初筛）：零第三方依赖。

模型归属 DSH，aimem 只保存一个可选的 provider/model 路由名，绝无端点或密钥：
1) 桥（首选）：DSH 插件在宿主进程里起一个 127.0.0.1 回环服务，用宿主自己的
   ctx.llm 调模型。配置里 pin 了 provider/model 就每次请求带上它；没 pin 就由宿主
   实时读 DSH 的模型选择。子进程只拿到本次启动的 URL 与随机 token
   （AIMEM_LLM_BRIDGE_URL / AIMEM_LLM_BRIDGE_TOKEN），鉴权、路由、重试、配额全在
   DSH 侧。
2) 直连（仅在无桥的 CLI/测试环境）：env AIMEM_LLM_BASE_URL / AIMEM_LLM_API_KEY /
   AIMEM_LLM_MODEL；或 env AIMEM_LLM_PROVIDER -> 读 DSH provider 注册表取地址与
   apiKeyEnv（~/.dsh 的 yml + .credentials.yaml），key 只在内存中使用。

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
# 最近一次“跟随模式”桥响应用的真实模型（比进程启动时的 env 更准）。
_LIVE: dict = {"provider": "", "model": ""}
# 路由名必须同时满足桥与配置写入端的形状，否则不当作 pin（避免静默降级）。
_ROUTE_PROVIDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_ROUTE_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}$")
FENCE = chr(96) * 3


def valid_route(provider, model) -> bool:
    """两个非空字符串且形状合法，才是一个能下发的 provider/model pin。"""
    if not isinstance(provider, str) or not isinstance(model, str):
        return False
    return bool(_ROUTE_PROVIDER.match(provider.strip())) and bool(_ROUTE_MODEL.match(model.strip()))


def clear_cache() -> None:
    _CACHE.clear()
    _LIVE["provider"] = _LIVE["model"] = ""


def _dsh_home() -> Path:
    # A portable Harness keeps its profile outside the user home.
    return Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")


def _bridge(env=None) -> dict:
    """本次进程的模型桥描述；没有桥返回空 dict。只认回环地址。"""
    env = os.environ if env is None else env
    url = (env.get("AIMEM_LLM_BRIDGE_URL") or "").strip().rstrip("/")
    token = (env.get("AIMEM_LLM_BRIDGE_TOKEN") or "").strip()
    if not url or not token:
        return {}
    if not (url.startswith("http://127.0.0.1:") or url.startswith("http://localhost:")):
        return {}
    return {"url": url, "token": token,
            "provider": (env.get("AIMEM_LLM_PROVIDER") or "").strip(),
            "model": (env.get("AIMEM_LLM_MODEL") or "").strip()}


def _bridge_chat(ep: dict, messages: list, *, max_tokens: int,
                 temperature: float, timeout_s: int) -> str:
    """把一次补全转给宿主桥；有 pin 用 pin，否则宿主用当前 DSH 模型作答。"""
    payload = {
        "messages": [{"role": str(m.get("role") or "user"),
                      "content": str(m.get("content") or "")} for m in messages],
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
    }
    # 只有配置里的 pin 才随请求下发；跟随模式不带，DSH 中途换模型下一次就生效。
    if ep.get("pinned") and ep.get("provider") and ep.get("model"):
        payload["model"] = {"provider": ep["provider"], "model": ep["model"]}
    req = urllib.request.Request(
        ep["base_url"] + "/chat",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + ep["api_key"]},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=max(5, int(timeout_s))) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        raise LLMError("bridge_unavailable: %s" % str(e)[:200])
    if not isinstance(data, dict) or data.get("ok") is not True:
        code = str((data or {}).get("error") or "") if isinstance(data, dict) else ""
        raise LLMError("model_call_failed: %s" % (code[:120] or "no_result"))
    actual = data.get("model")
    if isinstance(actual, dict):
        if actual.get("provider"):
            ep["provider"] = str(actual["provider"])
        if actual.get("model"):
            ep["model"] = str(actual["model"])
        # A pinned answer must not become the fallback route for later follow-mode calls.
        if not ep.get("pinned"):
            if actual.get("provider"):
                _LIVE["provider"] = str(actual["provider"])
            if actual.get("model"):
                _LIVE["model"] = str(actual["model"])
    return str(data.get("content") or "")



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

    有模型桥时只用桥。provider/model 的优先级：本次调用的 want > 配置里的 pin >
    最近一次桥响应的真实模型 > 进程启动时的 env 默认值；只有 pin（want 或配置）
    才标记 pinned，由 _bridge_chat 随请求下发。无桥时才走直连环境变量或 DSH
    provider 注册表。
    """
    llm_cfg = llm_cfg or {}
    env = os.environ
    want_provider = (provider or "").strip()
    want_model = (model or "").strip()
    bridge = _bridge(env)
    ck = (llm_cfg.get("provider"), llm_cfg.get("base_url"), llm_cfg.get("api_key"),
          llm_cfg.get("model"), want_provider, want_model,
          env.get("AIMEM_LLM_PROVIDER"), env.get("AIMEM_LLM_BASE_URL"),
          env.get("AIMEM_LLM_API_KEY"), env.get("AIMEM_LLM_MODEL"),
          bridge.get("url"), bridge.get("token"))
    if ck in _CACHE:
        return _CACHE[ck]

    if bridge:
        want_route = (want_provider and want_model)
        cfg_provider = str(llm_cfg.get("provider") or "").strip()
        cfg_model = str(llm_cfg.get("model") or "").strip()
        cfg_route = bool(cfg_provider and cfg_model and valid_route(cfg_provider, cfg_model))
        if want_route and not valid_route(want_provider, want_model):
            raise LLMError("invalid_model: provider/model 路由名不合法")
        if want_route:
            route = {"provider": want_provider.strip(), "model": want_model.strip()}
        elif cfg_route:
            route = {"provider": cfg_provider, "model": cfg_model}
        else:
            route = None
        out = {"bridge": True, "base_url": bridge["url"], "api_key": bridge["token"],
               "provider": route["provider"] if route else (_LIVE["provider"] or bridge["provider"]),
               "model": route["model"] if route else (_LIVE["model"] or bridge["model"] or "dsh"),
               "pinned": bool(route)}
        _CACHE[ck] = out
        return out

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


def bridge_status(timeout_s: int = 3) -> dict:
    """桥的健康状态与宿主当前模型；没有桥返回 {}。只读，不触发模型调用。"""
    ep = _bridge()
    if not ep:
        return {}
    req = urllib.request.Request(
        ep["url"] + "/status",
        headers={"Authorization": "Bearer " + ep["token"]}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=max(2, int(timeout_s))) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return {"available": False, "reason": "unreachable"}
    if not isinstance(data, dict) or data.get("ok") is not True:
        return {"available": False, "reason": "rejected"}
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    return {"available": True,
            "provider": str(model.get("provider") or ""),
            "model": str(model.get("model") or ""),
            "reason": str(data.get("reason") or "")}


def bridge_models(timeout_s: int = 5) -> dict:
    """宿主目录里的 provider/model 清单（只读，不触发模型调用）；没有桥返回 {}。"""
    ep = _bridge()
    if not ep:
        return {}
    req = urllib.request.Request(
        ep["url"] + "/models",
        headers={"Authorization": "Bearer " + ep["token"]}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=max(2, int(timeout_s))) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return {"available": False, "reason": "unreachable"}
    if not isinstance(data, dict) or data.get("ok") is not True:
        return {"available": False, "reason": "rejected"}
    out = {"available": bool(data.get("available")),
           "providers": data.get("providers") if isinstance(data.get("providers"), list) else [],
           "selection": data.get("selection") if isinstance(data.get("selection"), dict) else {}}
    if data.get("reason"):
        out["reason"] = str(data["reason"])
    return out


def model_tag(llm_cfg: dict, *, provider: str = None, model: str = None) -> str:
    """本次调用会用的模型标识（"provider/model"），用于证据溯源与去重哈希。"""
    try:
        ep = resolve(llm_cfg) if provider is None and model is None \
            else resolve(llm_cfg, provider=provider, model=model)
    except LLMError:
        return ""
    name = str(ep.get("model") or "").strip()
    route = str(ep.get("provider") or "").strip()
    if route and name:
        return route + "/" + name
    return name or route or ""


def chat(llm_cfg: dict, messages: list, *, max_tokens: int = 2000,
         temperature: float = 0.2, timeout_s: int = 90,
         provider: str = None, model: str = None) -> str:
    from .model_privacy import protected_messages
    messages = protected_messages(messages)
    ep = resolve(llm_cfg, provider=provider, model=model)
    if ep.get("bridge"):
        return _bridge_chat(ep, messages, max_tokens=max_tokens,
                            temperature=temperature, timeout_s=timeout_s)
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
