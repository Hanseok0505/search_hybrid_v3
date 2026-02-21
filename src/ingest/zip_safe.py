import os, zipfile, shutil
from dataclasses import dataclass
from typing import List, Tuple
from src.common.config import env, env_bool

@dataclass
class ZipExtractResult:
    extracted_paths: List[str]
    blocked: List[Tuple[str, str]]

def _norm_block_exts() -> set[str]:
    raw = env("ZIP_BLOCK_EXTS", ".exe,.dll,.bat,.cmd,.sh,.ps1")
    return {x.strip().lower() for x in raw.split(",") if x.strip()}

def safe_extract_zip(zip_path: str, dest_dir: str, depth: int = 0) -> ZipExtractResult:
    max_files = int(env("ZIP_MAX_FILES", "2000"))
    max_total = int(env("ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES", str(2 * 1024**3)))
    max_single = int(env("ZIP_MAX_SINGLE_FILE_BYTES", str(256 * 1024**2)))
    max_depth = int(env("ZIP_MAX_DEPTH", "3"))
    max_ratio = float(env("ZIP_MAX_COMPRESSION_RATIO", "200"))

    block_exts = _norm_block_exts()
    block_traversal = env_bool("ZIP_BLOCK_PATH_TRAVERSAL","true")
    block_encrypted = env_bool("ZIP_BLOCK_ENCRYPTED","true")

    if depth > max_depth:
        raise RuntimeError(f"ZIP max depth exceeded: {depth} > {max_depth}")

    os.makedirs(dest_dir, exist_ok=True)
    extracted, blocked = [], []
    total = 0

    with zipfile.ZipFile(zip_path, "r") as z:
        members = z.infolist()
        if len(members) > max_files:
            raise RuntimeError(f"ZIP too many entries: {len(members)} > {max_files}")

        for info in members:
            name = info.filename
            if name.endswith("/"):
                continue

            if block_encrypted and (info.flag_bits & 0x1):
                blocked.append((name, "encrypted_entry"))
                continue

            if info.compress_size > 0:
                ratio = (info.file_size / info.compress_size)
                if ratio > max_ratio:
                    blocked.append((name, f"compression_ratio_too_high:{ratio:.1f}"))
                    continue

            if block_traversal:
                norm = os.path.normpath(name).replace("\\", "/")
                if norm.startswith("../") or os.path.isabs(norm):
                    blocked.append((name, "path_traversal"))
                    continue

            ext = os.path.splitext(name)[1].lower()
            if ext in block_exts:
                blocked.append((name, f"blocked_ext:{ext}"))
                continue

            if info.file_size > max_single:
                blocked.append((name, f"single_file_too_large:{info.file_size}"))
                continue

            total += info.file_size
            if total > max_total:
                raise RuntimeError(f"ZIP total uncompressed too large: {total} > {max_total}")

            out_path = os.path.join(dest_dir, *name.split("/"))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with z.open(info, "r") as src, open(out_path, "wb") as dst:
                shutil.copyfileobj(src, dst)

            extracted.append(out_path)

    return ZipExtractResult(extracted_paths=extracted, blocked=blocked)
