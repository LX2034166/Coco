"""仅本机 Ollama 嵌入：不带凭据、不走代理、不允许重定向或云端回退。"""
import hashlib
import ipaddress
import json
import math
import time
import urllib.request
from urllib.parse import urlsplit


class EmbeddingError(RuntimeError):
    pass


class EmbeddingBatch(list):
    def __init__(self, vectors, model_key):
        super().__init__(vectors)
        self.model_key = model_key


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def local_endpoint(value):
    parts = urlsplit(str(value))
    try:
        local = parts.hostname == "localhost" or ipaddress.ip_address(parts.hostname).is_loopback
    except (ValueError, TypeError):
        local = False
    if (not local or parts.scheme != "http" or parts.username or parts.password
            or parts.query or parts.fragment or parts.path not in ("", "/")):
        raise ValueError("嵌入地址只允许本机HTTP服务，例如 http://127.0.0.1:11434")
    return str(value).rstrip("/")


def unit_vector(values):
    if not isinstance(values, list) or not 16 <= len(values) <= 4096:
        raise EmbeddingError("嵌入向量维度无效")
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in values):
        raise EmbeddingError("嵌入向量含无效数值")
    norm = math.sqrt(sum(x * x for x in values))
    if not math.isfinite(norm) or not norm:
        raise EmbeddingError("嵌入模型返回零向量")
    return [x / norm for x in values]


class OllamaEmbedding:
    def __init__(self, endpoint="http://127.0.0.1:11434", model="qwen3-embedding:0.6b"):
        self.endpoint = local_endpoint(endpoint)
        self.model = str(model).strip()
        if not self.model or len(self.model) > 160 or self.model.lower().endswith((":cloud", "-cloud")):
            raise ValueError("嵌入模型名无效")
        self.key = ""
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def _request(self, route, payload=None, timeout=3):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        request = urllib.request.Request(self.endpoint + route, data=data,
                                         headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=timeout) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise EmbeddingError("本地嵌入返回过大")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise EmbeddingError("本地嵌入响应格式无效")
            return result
        except (OSError, ValueError):
            raise EmbeddingError("本地Ollama嵌入暂不可用，请检查服务与模型；已保留关键词检索") from None

    def identify(self, timeout=3):
        models = self._request("/api/tags", timeout=timeout).get("models", [])
        if not isinstance(models, list):
            raise EmbeddingError("本地模型清单格式无效")
        item = next((m for m in models if isinstance(m, dict) and m.get("name") == self.model), None)
        if not item or not item.get("digest"):
            raise EmbeddingError("Ollama中找不到指定的本地嵌入模型")
        if item.get("remote_host") or item.get("remote_model"):
            raise EmbeddingError("个人库不使用Ollama云端模型，请选择本地嵌入模型")
        self.key = hashlib.sha256((self.endpoint + self.model + item["digest"] + ":rag-v1").encode()).hexdigest()
        return self.key

    def encode(self, texts, *, query=False, timeout=20):
        if not 1 <= len(texts) <= 8 or any(not isinstance(t, str) or len(t) > 4000 for t in texts):
            raise ValueError("嵌入每批1～8段，每段最多4000字")
        deadline = time.monotonic() + timeout
        def remaining():
            left = deadline - time.monotonic()
            if left <= 0:
                raise EmbeddingError("本地嵌入超时，继续关键词检索")
            return left
        original_key = self.identify(timeout=remaining())
        inputs = [("Instruct: Retrieve personal memories relevant to the user's message.\nQuery: " + t)
                  if query else t for t in texts]
        result = self._request("/api/embed", dict(model=self.model, input=inputs, truncate=False,
                                                 keep_alive="10m"), timeout=remaining())
        if self.identify(timeout=remaining()) != original_key:
            raise EmbeddingError("嵌入期间模型已变更，本次向量未使用")
        vectors = result.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise EmbeddingError("嵌入返回的条数不匹配")
        vectors = [unit_vector(v) for v in vectors]
        if len({len(v) for v in vectors}) != 1:
            raise EmbeddingError("嵌入向量维度不一致")
        return EmbeddingBatch(vectors, original_key)
