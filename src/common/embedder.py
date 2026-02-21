import numpy as np, requests
from src.common.config import env

class Embedder:
    def __init__(self):
        self.mode = env("EMBED_MODE","local")
        self.dim = int(env("MILVUS_DIM","768"))
        self._model = None
        if self.mode == "local":
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(env("LOCAL_EMBED_MODEL","BAAI/bge-m3"))

    def embed(self, texts):
        if self.mode == "local":
            return np.asarray(self._model.encode(texts, normalize_embeddings=True), dtype=np.float32)

        base = env("EMBED_API_BASE")
        key = env("EMBED_API_KEY")
        r = requests.post(
            f"{base}/embeddings",
            headers={"Authorization": f"Bearer {key}"},
            json={"model":"text-embedding-3-large","input":texts},
            timeout=60
        )
        r.raise_for_status()
        return np.asarray([d["embedding"] for d in r.json()["data"]], dtype=np.float32)
