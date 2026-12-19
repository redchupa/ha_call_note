"""A small embedding server for Call Note's meaning search.

Answers POST /v1/embeddings in the OpenAI format:
  {"model": "...", "input": ["text", ...], "input_type": "query" | "document"}
and POST /v1/rerank (how well does each document answer the query, 0 to 1):
  {"query": "...", "documents": ["text", ...]}
and POST /v1/power/off: switch this machine off in a minute, for Call Note's
"switch off when the work is done". Refused (409) while somebody is signed in.
The model runs on this machine (fastembed, ONNX on the CPU); nothing is sent
anywhere else and no text is written to the log. Only the addresses listed in
allow.txt (one per line) and this machine itself are answered.
"""
import json, os, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.environ.get("CALLNOTE_EMBED_MODEL", "intfloat/multilingual-e5-large")
PORT = int(os.environ.get("CALLNOTE_EMBED_PORT", "10301"))
THREADS = int(os.environ.get("CALLNOTE_EMBED_THREADS", "8"))
MAX_BODY = 4 * 1024 * 1024
MAX_TEXTS = 64
MAX_CHARS = 4000
RERANK_MODEL = os.environ.get("CALLNOTE_RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
MAX_DOCS = 200
MAX_DOC_CHARS = 1200

_lock = threading.Lock()
_model = None
_reranker = None


def allowed():
    hosts = {"127.0.0.1", "::1"}
    try:
        with open(os.path.join(HERE, "allow.txt"), encoding="utf-8") as f:
            hosts.update(line.strip() for line in f if line.strip())
    except OSError:
        pass
    return hosts


def model():
    global _model
    if _model is None:
        from fastembed import TextEmbedding
        _model = TextEmbedding(MODEL, cache_dir=os.path.join(HERE, "embed-models"), threads=THREADS)
    return _model


def embed(texts, kind):
    # The e5 models were trained with these prefixes.
    if "e5" in MODEL.lower():
        prefix = "query: " if kind == "query" else "passage: "
        texts = [prefix + t for t in texts]
    with _lock:
        return [v.tolist() for v in model().embed(texts, batch_size=8)]


def rerank(query, documents):
    """One score from 0 to 1 per document. The model is loaded on first use."""
    global _reranker
    import math
    with _lock:
        if _reranker is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
            _reranker = TextCrossEncoder(RERANK_MODEL, cache_dir=os.path.join(HERE, "embed-models"), threads=THREADS)
        scores = list(_reranker.rerank(query, documents, batch_size=8))
    return [1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, float(s))))) for s in scores]


def signed_in():
    """Is somebody using this machine? Unknown counts as yes: never switch off then."""
    if os.name != "nt":
        return True  # only Windows is handled here
    try:
        # Bytes, not text: quser answers in the system's own code page, and
        # decoding that as UTF-8 fails on a non-English Windows.
        out = subprocess.run(["quser"], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    # quser lists sessions on stdout; with nobody signed in it prints nothing there.
    return len([line for line in (out.stdout or b"").splitlines() if line.strip()]) > 1


def power_off():
    if os.environ.get("CALLNOTE_POWER_OFF", "1") != "1":
        return 403, {"error": "switched off in this server"}
    if signed_in():
        return 409, {"error": "in use"}
    try:
        done = subprocess.run(
            ["shutdown", "/s", "/t", "60", "/c", "Call Note: the work is done"],
            capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return 500, {"error": "failed"}
    if done.returncode != 0:
        return 500, {"error": "failed"}
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} switching off in 60 seconds (asked by Call Note)", flush=True)
    return 200, {"ok": True, "seconds": 60}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # no request lines, no text
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.client_address[0] not in allowed():
            return self._send(403, {"error": "not allowed"})
        self._send(200, {"model": MODEL, "ready": _model is not None})

    def do_POST(self):
        if self.client_address[0] not in allowed():
            return self._send(403, {"error": "not allowed"})
        path = self.path.rstrip("/")
        if path == "/v1/power/off":
            return self._send(*power_off())
        if path not in ("/v1/embeddings", "/v1/rerank"):
            return self._send(404, {"error": "unknown path"})
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_BODY:
                return self._send(413, {"error": "bad size"})
            body = json.loads(self.rfile.read(size))
            if path == "/v1/rerank":
                query, docs = body["query"], body["documents"]
                if not isinstance(query, str) or not query.strip() or not isinstance(docs, list):
                    return self._send(400, {"error": "bad input"})
                if not docs or len(docs) > MAX_DOCS or not all(isinstance(d, str) for d in docs):
                    return self._send(400, {"error": "bad input"})
                scores = rerank(query[:MAX_CHARS], [d[:MAX_DOC_CHARS] for d in docs])
                return self._send(200, {
                    "model": RERANK_MODEL,
                    "results": [{"index": i, "relevance_score": round(s, 5)} for i, s in enumerate(scores)],
                })
            texts = body["input"]
            if isinstance(texts, str):
                texts = [texts]
            if not texts or len(texts) > MAX_TEXTS or not all(isinstance(t, str) for t in texts):
                return self._send(400, {"error": "bad input"})
            vectors = embed([t[:MAX_CHARS] for t in texts], body.get("input_type"))
        except (ValueError, KeyError, TypeError):
            return self._send(400, {"error": "bad request"})
        except Exception as err:  # the name only: never the text
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} embed failed: {type(err).__name__}", flush=True)
            return self._send(500, {"error": "failed"})
        self._send(200, {
            "object": "list", "model": MODEL,
            "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)],
        })


if __name__ == "__main__":
    model()  # load (and on the first run download) before answering
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} embedding server ready: {MODEL} on port {PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
